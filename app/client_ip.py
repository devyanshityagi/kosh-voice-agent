"""The caller's IP address, for the per-caller limits that protect the demo's API credit.

A caller can send any X-Forwarded-For header, and proxies only append to it, so its left-most
entries are whatever the caller typed. Only values written by the hosting platform's own proxy
are trusted, in this order:

1. the header named by settings.client_ip_header, which the platform's edge sets on every
   request (on Render: CF-Connecting-IP, from the Cloudflare edge in front of every service);
2. the X-Forwarded-For entry settings.trusted_proxy_hops places from the right, which the
   nearest proxy appended;
3. the address of the TCP peer.

A value that is not an IP address is ignored, so a caller cannot invent new limiter keys.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping

from .config import settings


def _ip(value: str | None) -> str | None:
    value = (value or "").strip()
    if value.startswith("["):  # [2001:db8::1]:443
        value = value[1:].split("]", 1)[0]
    elif value.count(":") == 1:  # 203.0.113.7:443
        value = value.split(":", 1)[0]
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


def client_ip(
    headers: Mapping[str, str],
    peer: str | None,
    *,
    trusted_header: str | None = None,
    proxy_hops: int | None = None,
) -> str:
    header = settings.client_ip_header if trusted_header is None else trusted_header
    hops = settings.trusted_proxy_hops if proxy_hops is None else proxy_hops
    if header:
        ip = _ip(headers.get(header))
        if ip:
            return ip
    if hops > 0:
        chain = [part.strip() for part in (headers.get("x-forwarded-for") or "").split(",") if part.strip()]
        if chain:
            ip = _ip(chain[-min(hops, len(chain))])
            if ip:
                return ip
    return peer or "unknown"
