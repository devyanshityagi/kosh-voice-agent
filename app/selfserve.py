"""Data and actions for the self-serve pages: cards, eligibility, starting an application and FAQ.

Everything here is local and deterministic: no model is called, so these pages cost no API
credit. The pages reuse the voice agent's own sources (the card catalogue, the eligibility
rules, the FAQ and the lead store), so the website and Simran always give the same answers.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections import defaultdict, deque
from functools import lru_cache
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import catalog, knowledge, leads
from .config import DATA_DIR, settings
from .text_utils import normalize_mobile

router = APIRouter()

MAX_BODY_BYTES = 4096

# The ranges a person could plausibly enter. Anything outside is a typo, not a profile.
NUMBER_FIELDS: dict[str, tuple[float, float, str]] = {
    "age": (14, 110, "Enter an age between 14 and 110"),
    "monthly_income_inr": (0, 100_000_000, "Enter a monthly income in rupees"),
    "annual_itr_inr": (0, 10_000_000_000, "Enter the income on your last ITR, in rupees"),
    "credit_score": (300, 900, "Credit scores run from 300 to 900"),
    "has_fixed_deposit_inr": (0, 1_000_000_000, "Enter the deposit amount in rupees"),
    "business_vintage_years": (0, 80, "Enter the number of years in business"),
}


def _rupees_in_text(value: Any) -> Any:
    """The data files write "Rs 1,500"; the pages show "₹1,500"."""
    if isinstance(value, str):
        return re.sub(r"\bRs\.?\s*(?=\d)", "₹", value)
    if isinstance(value, list):
        return [_rupees_in_text(v) for v in value]
    if isinstance(value, dict):
        return {k: _rupees_in_text(v) for k, v in value.items()}
    return value


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


async def _json_body(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    # JSON only: a JSON content type forces a CORS preflight that this server never approves,
    # so other web sites cannot submit these forms from a visitor's browser.
    if not request.headers.get("content-type", "").lower().startswith("application/json"):
        return None, JSONResponse({"detail": "Send JSON"}, status_code=415)
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > MAX_BODY_BYTES:
        return None, JSONResponse({"detail": "Too large"}, status_code=413)
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        return None, JSONResponse({"detail": "Too large"}, status_code=413)
    try:
        payload = json.loads(body)
    except ValueError:
        return None, JSONResponse({"detail": "Bad JSON"}, status_code=400)
    if not isinstance(payload, dict):
        return None, JSONResponse({"detail": "Expected an object"}, status_code=400)
    return payload, None


def _number(payload: dict[str, Any], name: str, errors: dict[str, str]) -> float | None:
    """An optional number field: blank means "not given"; anything else must be in range."""
    raw = payload.get(name)
    if raw is None or raw == "":
        return None
    low, high, message = NUMBER_FIELDS[name]
    try:
        value = float(str(raw).replace(",", "").strip()) if not isinstance(raw, bool) else None
    except ValueError:
        value = None
    if value is None or value != value or not low <= value <= high:
        errors[name] = message
        return None
    return value


def _text(payload: dict[str, Any], name: str, limit: int) -> str:
    return re.sub(r"\s+", " ", str(payload.get(name) or "")).strip()[:limit]


def _card(card_id: Any) -> dict[str, Any] | None:
    return next((c for c in catalog.cards() if c["id"] == card_id), None)


class ApplicationLimiter:
    """Caps web applications per visitor and per day, so the in-memory store cannot be flooded."""

    def __init__(self) -> None:
        self.by_ip: dict[str, deque[float]] = defaultdict(deque)
        self.day = time.strftime("%Y-%m-%d")
        self.today = 0
        self._lock = threading.Lock()

    def try_acquire(self, ip: str) -> str | None:
        now = time.time()
        with self._lock:
            day = time.strftime("%Y-%m-%d")
            if day != self.day:
                self.day, self.today = day, 0
            recent = self.by_ip[ip]
            while recent and now - recent[0] > 3600:
                recent.popleft()
            if len(recent) >= settings.max_applications_per_ip_per_hour:
                return "You've sent several applications in the last hour. Please try again later."
            if self.today >= settings.max_applications_per_day:
                return "We can't take more applications today. Please try again tomorrow."
            recent.append(now)
            self.today += 1
            return None


limiter = ApplicationLimiter()


# ---------------------------------------------------------------- read-only data
@router.get("/api/catalog")
async def full_catalog() -> dict[str, Any]:
    data = catalog.load_catalog()
    return {
        "bank": {"name": data["bank"]["name"], "helpline": data["bank"].get("helpline")},
        "common": _rupees_in_text(data["common"]),
        "cards": [_rupees_in_text(dict(card)) for card in catalog.cards()],
    }


@lru_cache(maxsize=1)
def _faq() -> dict[str, Any]:
    entries = knowledge._parse_faq_markdown((DATA_DIR / "faq.md").read_text(encoding="utf-8"))
    categories: list[dict[str, Any]] = []
    for entry in entries:
        if not categories or categories[-1]["name"] != entry.category:
            categories.append({"name": entry.category, "entries": []})
        categories[-1]["entries"].append({
            "id": entry.id,
            "question": entry.question,
            "answer": _rupees_in_text(entry.answer),
            "tags": entry.tags,
        })
    return {"count": len(entries), "categories": categories}


@router.get("/api/faq")
async def faq() -> dict[str, Any]:
    return _faq()


# ---------------------------------------------------------------- eligibility
@router.post("/api/eligibility")
async def eligibility(request: Request):
    payload, error = await _json_body(request)
    if error:
        return error
    errors: dict[str, str] = {}
    employment = payload.get("employment_type")
    if employment not in catalog.EMPLOYMENT_TYPES:
        errors["employment_type"] = "Choose how you earn"
    numbers = {name: _number(payload, name, errors) for name in NUMBER_FIELDS}
    card_id = payload.get("card_id") or None
    if card_id is not None and not _card(card_id):
        errors["card_id"] = "Unknown card"
    if errors:
        return JSONResponse({"status": "invalid", "errors": errors}, status_code=400)

    chosen = [_card(card_id)] if card_id else catalog.cards()
    results = []
    for card in chosen:
        result = catalog.check_eligibility(
            card["id"],
            age=int(numbers["age"]) if numbers["age"] is not None else None,
            employment_type=employment,
            monthly_income_inr=numbers["monthly_income_inr"],
            annual_itr_inr=numbers["annual_itr_inr"],
            credit_score=int(numbers["credit_score"]) if numbers["credit_score"] is not None else None,
            has_fixed_deposit_inr=numbers["has_fixed_deposit_inr"],
            business_vintage_years=numbers["business_vintage_years"],
            _suggest_alternatives=False,
        )
        result.pop("note", None)
        results.append(result)
    return {
        "results": results,
        "note": "Indicative only. Final approval is subject to Kosh Bank's credit assessment and KYC.",
    }


# ---------------------------------------------------------------- applications
# Starting an application only: a card, name, mobile and city, with consent, get a reference
# number. KYC, the income check and the credit decision come later and are not part of this site.
@router.post("/api/applications")
async def apply(request: Request):
    payload, error = await _json_body(request)
    if error:
        return error
    errors: dict[str, str] = {}
    card = _card(payload.get("card_id"))
    if not card:
        errors["card_id"] = "Choose a card"
    full_name = _text(payload, "full_name", 80)
    if len(full_name) < 2 or not re.search(r"[^\W\d_]", full_name) or re.search(r"\d", full_name):
        errors["full_name"] = "Enter your full name"
    mobile = normalize_mobile(str(payload.get("mobile_number") or ""))
    if not mobile:
        errors["mobile_number"] = "Enter a 10-digit mobile number starting with 6, 7, 8 or 9"
    city = _text(payload, "city", 60)
    if len(city) < 2 or not re.search(r"[^\W\d_]", city):
        errors["city"] = "Enter your city"
    if payload.get("consent_given") is not True:
        errors["consent_given"] = "Please confirm to continue"
    if errors:
        return JSONResponse({"status": "invalid", "errors": errors}, status_code=400)

    refusal = limiter.try_acquire(_client_ip(request))
    if refusal:
        return JSONResponse({"status": "limited", "message": refusal}, status_code=429)
    lead = leads.add_lead("application", {
        "full_name": full_name,
        "mobile_number": mobile,
        "city": city,
        "card": card["name"],
        "card_id": card["id"],
        "channel": "web form",
    }, session_id="web")
    return {
        "status": "started",
        "reference_id": lead["reference_id"],
        "card": card["name"],
        "card_id": card["id"],
        "lead": leads.public_view(lead),
    }
