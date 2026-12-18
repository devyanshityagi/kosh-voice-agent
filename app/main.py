"""FastAPI entry point: static web app, WebSocket voice endpoint and small JSON APIs."""

from __future__ import annotations

import json
import logging
import secrets
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import httpx
from fastapi import FastAPI, Query, Request, WebSocket
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import catalog, leads, review, selfserve
from .client_ip import client_ip
from .config import STATIC_DIR, env, settings
from .session import VoiceSession

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("kosh")


class SessionLimiter:
    """Protects a public demo (and its API credits) from overuse."""

    def __init__(self) -> None:
        self.active = 0
        self.by_ip: dict[str, deque[float]] = defaultdict(deque)
        self.day = time.strftime("%Y-%m-%d")
        self.today = 0
        self.seconds_today = 0.0  # wall-clock call time today, across all callers

    def _roll_day(self) -> None:
        day = time.strftime("%Y-%m-%d")
        if day != self.day:
            self.day, self.today, self.seconds_today = day, 0, 0.0

    def try_acquire(self, ip: str) -> str | None:
        now = time.time()
        self._roll_day()
        recent = self.by_ip[ip]
        while recent and now - recent[0] > 3600:
            recent.popleft()
        if self.active >= settings.max_concurrent_sessions:
            return "All demo lines are busy right now. Please try again in a minute."
        if len(recent) >= settings.max_sessions_per_ip_per_hour:
            return "You've reached this demo's hourly call limit. Please try again a little later."
        if self.today >= settings.max_sessions_per_day or self.seconds_today >= settings.max_call_minutes_per_day * 60:
            return "This demo has reached today's call limit. Please try again tomorrow."
        self.active += 1
        self.today += 1
        recent.append(now)
        return None

    def release(self, seconds: float = 0.0) -> None:
        self.active = max(0, self.active - 1)
        self._roll_day()
        self.seconds_today += max(0.0, seconds)


limiter = SessionLimiter()


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.http = httpx.AsyncClient(limits=httpx.Limits(max_connections=64, max_keepalive_connections=32), timeout=30.0)
    if not settings.sarvam_api_key:
        log.warning("SARVAM_API_KEY is not set: calls will fail until it is configured")
    yield
    await app.state.http.aclose()


app = FastAPI(title="Kosh Bank AI card advisor (demo)", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    # Pages and their scripts are revalidated on every load (a cheap 304 when unchanged), so
    # after a deploy no browser mixes a cached page with a newer script or the reverse.
    path = request.url.path
    if path in ("/", "/architecture") or path in SITE_PAGES or path.startswith(("/static/", "/cards/")):
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


@app.websocket("/ws")
async def voice_ws(ws: WebSocket) -> None:
    await ws.accept()
    if not settings.sarvam_api_key:
        await ws.send_json({"type": "error", "fatal": True, "message": "The server is missing its Sarvam API key."})
        await ws.close()
        return
    ip = client_ip(ws.headers, ws.client.host if ws.client else None)
    refusal = limiter.try_acquire(ip)
    if refusal:
        await ws.send_json({"type": "error", "fatal": True, "message": refusal})
        await ws.close()
        return
    started = time.monotonic()
    try:
        await VoiceSession(ws, app.state.http, ip).run()
    finally:
        limiter.release(time.monotonic() - started)


@app.get("/api/health")
async def health() -> dict:
    return {
        "ok": True,
        "sarvam_key_configured": bool(settings.sarvam_api_key),
        "active_sessions": limiter.active,
        "models": {"stt": settings.stt_model, "llm": settings.llm_model, "tts": settings.tts_model},
    }


# Temporary: the check below answers until this time and then returns 404, so it switches
# itself off on the live app without another deploy.
IP_CHECK_UNTIL = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc).timestamp()


@app.get("/api/ip-check")
async def ip_check(request: Request) -> JSONResponse:
    """TEMPORARY: shows the caller which IP headers reach the app, to confirm on the live host
    that the limits key on one a caller cannot fake. Removed once confirmed."""
    if time.time() > IP_CHECK_UNTIL:
        raise StarletteHTTPException(status_code=404)
    h = request.headers
    peer = request.client.host if request.client else None
    return JSONResponse({
        "resolved": client_ip(h, peer),
        "trusted_header": settings.client_ip_header,
        "x-forwarded-for": h.get("x-forwarded-for"),
        "cf-connecting-ip": h.get("cf-connecting-ip"),
        "true-client-ip": h.get("true-client-ip"),
        "x-real-ip": h.get("x-real-ip"),
        "forwarded": h.get("forwarded"),
        "peer": peer,
        "commit": (env("RENDER_GIT_COMMIT") or "")[:7],
    }, headers={"Cache-Control": "no-store"})


@app.get("/api/cards")
async def list_cards() -> list[dict]:
    out = []
    for c in catalog.cards():
        fee = "Lifetime free" if c["annual_fee_inr"] == 0 else f"{catalog.rupees(c['annual_fee_inr'])} + GST"
        out.append({
            "id": c["id"],
            "name": c["name"],
            "tier": c["tier"],
            "headline": c["headline"],
            "fee": fee,
            "best_for": c["best_for"],
            "network": (c.get("networks") or [""])[0],
            "reward_type": c.get("reward_type"),
            "lounges_per_year": (c.get("lounge_domestic_per_year") or 0) + (c.get("lounge_international_per_year") or 0),
            "forex_markup_pct": c.get("forex_markup_pct"),
        })
    return out


@app.get("/api/leads")
async def list_leads(key: str = Query(default="")):
    # Admin-only view of (masked) demo leads. Hidden unless ADMIN_KEY is set and matches.
    if not settings.admin_key or not secrets.compare_digest(key, settings.admin_key):
        return JSONResponse({"detail": "Not found"}, status_code=404)
    return {"leads": leads.list_leads()}


_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


def _local_page_request(request: Request) -> bool:
    """A post from one of this server's own pages, opened on this computer.

    Browsers send Origin with every POST. Requiring a loopback Host as well means that even if
    REVIEW_NOTES were switched on by mistake on a public server, nobody could save notes there,
    and a web page that points its own domain at 127.0.0.1 cannot save notes either.
    """
    host = request.headers.get("host", "")
    hostname = host.rsplit(":", 1)[0] if host.count(":") <= 1 else host.rsplit("]", 1)[0] + "]"
    if hostname not in _LOOPBACK_HOSTS:
        return False
    return request.headers.get("origin") in (f"http://{host}", f"https://{host}")


@app.get("/api/review-notes")
async def review_notes_status():
    # Local review mode only (REVIEW_NOTES=1); the public deployment answers 404.
    if not settings.review_notes:
        return JSONResponse({"detail": "Not found"}, status_code=404)
    return {"enabled": True, "file": "review/notes.md"}


@app.post("/api/review-notes")
async def save_review_notes(request: Request):
    if not settings.review_notes:
        return JSONResponse({"detail": "Not found"}, status_code=404)
    # JSON from this site only. A JSON content type forces a CORS preflight that this server
    # never approves, so another web page open in the same browser cannot post notes here.
    if not request.headers.get("content-type", "").lower().startswith("application/json"):
        return JSONResponse({"detail": "Send JSON"}, status_code=415)
    if not _local_page_request(request):
        return JSONResponse({"detail": "Forbidden"}, status_code=403)
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > review.MAX_BODY_BYTES:
        return JSONResponse({"detail": "Too many notes"}, status_code=413)
    body = await request.body()
    if len(body) > review.MAX_BODY_BYTES:
        return JSONResponse({"detail": "Too many notes"}, status_code=413)
    try:
        payload = json.loads(body)
    except ValueError:
        return JSONResponse({"detail": "Bad JSON"}, status_code=400)
    raw = payload.get("notes") if isinstance(payload, dict) else None
    if not isinstance(raw, list) or len(raw) > review.MAX_NOTES:
        return JSONResponse({"detail": "Expected a list of notes"}, status_code=400)
    notes = [note for note in map(review.clean_note, raw) if note]
    review.write_notes(notes)
    log.info("saved %d review notes", len(notes))
    return {"saved": len(notes), "file": "review/notes.md"}


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/architecture")
async def architecture() -> FileResponse:
    return FileResponse(STATIC_DIR / "architecture.html")


# Self-serve pages: one page shell; static/site.js draws the section named by the path.
SITE_PAGES = ("/cards", "/eligibility", "/apply", "/faq")
app.include_router(selfserve.router)


@app.get("/cards")
@app.get("/eligibility")
@app.get("/apply")
@app.get("/faq")
async def site_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "site.html")


@app.get("/cards/{card_id}")
async def card_page(card_id: str) -> FileResponse:
    known = any(card["id"] == card_id for card in catalog.cards())
    return FileResponse(STATIC_DIR / "site.html", status_code=200 if known else 404)


# A mistyped address gets the site's own "Page not found" page (still a 404) rather than raw
# JSON. API, static-file and socket addresses keep the plain JSON answer, as does favicon.ico.
_JSON_404_PREFIXES = ("/api/", "/static/", "/ws", "/favicon.ico")


@app.exception_handler(StarletteHTTPException)
async def not_found_page(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 404 and request.method in ("GET", "HEAD") and not request.url.path.startswith(_JSON_404_PREFIXES):
        return FileResponse(STATIC_DIR / "site.html", status_code=404, headers={"Cache-Control": "no-cache"})
    return await http_exception_handler(request, exc)


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
