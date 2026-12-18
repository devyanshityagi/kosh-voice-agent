"""Review notes: comments left on the web page in review mode, saved for the developer.

Review mode is a local tool. The page loads its overlay only with ?review=1, and the server
accepts notes only when REVIEW_NOTES=1 is set, so a public deployment never stores them.
Each save replaces review/notes.json (raw) and review/notes.md (readable) with the full list,
which the browser keeps.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import BASE_DIR

REVIEW_DIR = BASE_DIR / "review"
MAX_NOTES = 300
MAX_BODY_BYTES = 512_000
IST = timezone(timedelta(hours=5, minutes=30))

# Text fields a note may carry, with their maximum length. Anything else is dropped.
TEXT_LIMITS = {
    "id": 40,
    "text": 4000,
    "page": 120,
    "selector": 800,
    "label": 300,
    "snippet": 300,
    "viewport": 20,
    "scheme": 10,
    "phase": 20,
    "tab": 20,
    "state": 20,
    "time": 40,
}
PAGE_NAMES = {
    "/": "Demo page",
    "/architecture": "Architecture note",
    "/cards": "Cards page",
    "/eligibility": "Eligibility page",
    "/apply": "Apply page",
    "/faq": "FAQ page",
}


def page_name(page: str) -> str:
    if page in PAGE_NAMES:
        return PAGE_NAMES[page]
    if page.startswith("/cards/"):
        return f"Card page ({page[len('/cards/'):]})"
    return page


def clean_note(raw: Any) -> dict | None:
    """Keep only known fields, trimmed to size. A note without text is dropped."""
    if not isinstance(raw, dict):
        return None
    note: dict[str, Any] = {}
    for key, limit in TEXT_LIMITS.items():
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            # only the note itself keeps its line breaks; every other field is one line
            value = value.strip() if key == "text" else " ".join(value.split())
            note[key] = value[:limit]
    n = raw.get("n")
    if isinstance(n, int) and not isinstance(n, bool) and 0 < n < 100_000:
        note["n"] = n
    for key in ("fx", "fy"):  # where on the element the pin sits, as a fraction of its size
        value = raw.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            note[key] = round(min(1.0, max(0.0, float(value))), 4)
    if isinstance(raw.get("details"), bool):
        note["details"] = raw["details"]
    return note if note.get("text") else None


def _context(note: dict) -> str:
    bits = []
    if note.get("viewport"):
        bits.append(note["viewport"])
    if note.get("scheme"):
        bits.append(f"{note['scheme']} mode")
    phase = note.get("phase")
    if phase == "idle":
        bits.append("no call in progress")
    elif phase:
        bits.append(f"during a call ({note.get('state') or phase})")
    if note.get("tab"):
        bits.append(f"{note['tab']} tab")
    if note.get("details") is False:
        bits.append("pipeline details hidden")
    return ", ".join(bits)


def to_markdown(notes: list[dict], saved_at: datetime) -> str:
    count = f"{len(notes)} note{'' if len(notes) == 1 else 's'}"
    lines = ["# Review notes", "", f"Saved {saved_at:%d %b %Y, %H:%M} IST · {count}", ""]
    if not notes:
        lines.append("No notes.")
    # pages in the order of their first note
    first_n: dict[str, int] = {}
    for note in notes:
        page = note.get("page", "?")
        first_n[page] = min(first_n.get(page, 10**9), note.get("n", 10**9))
    for page in sorted(first_n, key=first_n.get):
        lines += [f"## {page_name(page)} (`{page}`)", ""]
        for note in sorted((x for x in notes if x.get("page", "?") == page), key=lambda x: x.get("n", 10**9)):
            lines += [f"### {note.get('n', '?')}. {note.get('label') or 'Note'}", ""]
            # the note's own words, quoted so that nothing in them reads as a heading of this file
            lines += [f"> {line}".rstrip() for line in note["text"].splitlines()] + [""]
            if note.get("snippet"):
                lines.append(f"- Element text: “{note['snippet']}”")
            context = _context(note)
            if context:
                lines.append(f"- Seen at: {context}")
            if note.get("selector"):
                lines.append(f"- Selector: `{note['selector'].replace('`', '')}`")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def write_notes(notes: list[dict], directory: Path | None = None) -> Path:
    """Replace the saved notes with this list; returns the path of the readable file."""
    directory = directory or REVIEW_DIR
    directory.mkdir(parents=True, exist_ok=True)
    saved_at = datetime.now(IST)
    payload = {"saved_at": saved_at.isoformat(timespec="seconds"), "notes": notes}
    _atomic_write(directory / "notes.json", json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    readable = directory / "notes.md"
    _atomic_write(readable, to_markdown(notes, saved_at))
    return readable
