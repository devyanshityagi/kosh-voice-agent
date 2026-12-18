"""In-memory lead store for the demo.

Leads live only in process memory (cleared on restart) and are capped, because
this public demo should never accumulate personal data. A production version
would push to the bank's CRM / LOS over an authenticated API instead.
"""

from __future__ import annotations

import secrets
import string
import threading
import time
from collections import deque
from typing import Any

from .text_utils import mask_mobile

_MAX_LEADS = 200
_lock = threading.Lock()
_leads: deque[dict[str, Any]] = deque(maxlen=_MAX_LEADS)


def _reference(prefix: str) -> str:
    alphabet = string.ascii_uppercase.replace("O", "").replace("I", "") + "23456789"
    return prefix + "-" + "".join(secrets.choice(alphabet) for _ in range(6))


def add_lead(kind: str, data: dict[str, Any], session_id: str) -> dict[str, Any]:
    ref = _reference("KA" if kind == "application" else "KC")
    lead = {
        "reference_id": ref,
        "kind": kind,
        "session_id": session_id,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()) + " UTC",
        **data,
    }
    with _lock:
        _leads.append(lead)
    return lead


def public_view(lead: dict[str, Any]) -> dict[str, Any]:
    """Masked copy that is safe to show in the UI or an admin page."""
    view = {k: v for k, v in lead.items() if k not in ("mobile_number", "session_id")}
    view["mobile_number"] = mask_mobile(lead.get("mobile_number"))
    return view


def list_leads() -> list[dict[str, Any]]:
    with _lock:
        return [public_view(lead) for lead in reversed(_leads)]
