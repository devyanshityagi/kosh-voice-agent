"""Runtime configuration, read from environment variables.

Secrets are never stored in files. On a developer's Windows machine the key can
also live in the user's environment (HKCU\\Environment), which a running process
may not have picked up yet, so we fall back to reading it from there.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
STATIC_DIR = BASE_DIR / "static"


def env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value:
        return value
    if os.name == "nt":  # local development on Windows only
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                reg_value, _ = winreg.QueryValueEx(key, name)
                if reg_value:
                    return str(reg_value)
        except OSError:
            pass
    return default


def env_int(name: str, default: int) -> int:
    try:
        return int(env(name, str(default)) or default)
    except ValueError:
        return default


def env_float(name: str, default: float) -> float:
    try:
        return float(env(name, str(default)) or default)
    except ValueError:
        return default


@dataclass
class Settings:
    sarvam_api_key: str | None = field(default_factory=lambda: env("SARVAM_API_KEY"))
    sarvam_base_url: str = field(default_factory=lambda: env("SARVAM_BASE_URL", "https://api.sarvam.ai") or "https://api.sarvam.ai")

    # Speech-to-text (Saaras v4). codemix keeps English words in Latin script and
    # Indic words in native script, which suits Hinglish-style sales calls.
    stt_model: str = field(default_factory=lambda: env("STT_MODEL", "saaras:v4") or "saaras:v4")
    stt_mode: str = field(default_factory=lambda: env("STT_MODE", "codemix") or "codemix")

    # LLM (OpenAI-compatible chat completions). Default: Sarvam-105B conversational variant.
    llm_base_url: str = field(default_factory=lambda: env("LLM_BASE_URL", "https://api.sarvam.ai/v2") or "https://api.sarvam.ai/v2")
    llm_model: str = field(default_factory=lambda: env("LLM_MODEL", "sarvam-105b-conversations") or "sarvam-105b-conversations")
    # Falls back to SARVAM_API_KEY only when the LLM endpoint is Sarvam's own (see __post_init__),
    # so a Sarvam key is never sent to another provider.
    llm_api_key: str | None = field(default_factory=lambda: env("LLM_API_KEY"))
    llm_temperature: float = field(default_factory=lambda: env_float("LLM_TEMPERATURE", 0.5))
    llm_max_tokens: int = field(default_factory=lambda: env_int("LLM_MAX_TOKENS", 400))

    # Text-to-speech (Bulbul v4 Flash, HTTP streaming, raw PCM).
    tts_model: str = field(default_factory=lambda: env("TTS_MODEL", "bulbul:v4-flash") or "bulbul:v4-flash")
    tts_sample_rate: int = field(default_factory=lambda: env_int("TTS_SAMPLE_RATE", 24000))
    tts_pace: float = field(default_factory=lambda: env_float("TTS_PACE", 1.05))

    # Abuse and cost guards for a public demo. A minute of conversation costs about ₹1.5 in
    # Sarvam API usage (see README), so the defaults keep a public link inside a small credit.
    max_concurrent_sessions: int = field(default_factory=lambda: env_int("MAX_CONCURRENT_SESSIONS", 2))
    max_session_seconds: int = field(default_factory=lambda: env_int("MAX_SESSION_SECONDS", 360))
    max_sessions_per_ip_per_hour: int = field(default_factory=lambda: env_int("MAX_SESSIONS_PER_IP_PER_HOUR", 5))
    max_sessions_per_day: int = field(default_factory=lambda: env_int("MAX_SESSIONS_PER_DAY", 25))
    # Daily talk-time budget across all callers, in wall-clock minutes (a conservative proxy for spend).
    max_call_minutes_per_day: int = field(default_factory=lambda: env_int("MAX_CALL_MINUTES_PER_DAY", 40))
    max_turns_per_session: int = field(default_factory=lambda: env_int("MAX_TURNS_PER_SESSION", 60))
    max_utterance_seconds: float = field(default_factory=lambda: env_float("MAX_UTTERANCE_SECONDS", 29.0))
    max_text_chars: int = field(default_factory=lambda: env_int("MAX_TEXT_CHARS", 400))
    # Web application form (no API cost, but the in-memory lead store must not be flooded).
    max_applications_per_ip_per_hour: int = field(default_factory=lambda: env_int("MAX_APPLICATIONS_PER_IP_PER_HOUR", 5))
    max_applications_per_day: int = field(default_factory=lambda: env_int("MAX_APPLICATIONS_PER_DAY", 100))
    # Where the per-caller limits read the caller's IP (see client_ip.py): a header the hosting
    # platform's edge sets and a caller cannot fake, else the X-Forwarded-For entry this many
    # places from the right. Render sets RENDER=true. Checked on the live app (December 2026):
    # Cloudflare in front of Render sets CF-Connecting-IP and refuses requests that try to send
    # their own, and X-Forwarded-For ends with the caller's address, a Cloudflare address and a
    # Render-internal address, so the fallback there is three places from the right.
    client_ip_header: str = field(default_factory=lambda: (
        env("CLIENT_IP_HEADER", "cf-connecting-ip" if env("RENDER") else "") or "").strip().lower())
    trusted_proxy_hops: int = field(default_factory=lambda: env_int("TRUSTED_PROXY_HOPS", 3 if env("RENDER") else 1))

    admin_key: str | None = field(default_factory=lambda: env("ADMIN_KEY"))
    log_transcripts: bool = field(default_factory=lambda: (env("LOG_TRANSCRIPTS", "0") or "0") == "1")
    # Local review mode (?review=1): lets the server save notes left on the page to review/.
    # Off unless set, and never set on the public deployment.
    review_notes: bool = field(default_factory=lambda: (env("REVIEW_NOTES", "0") or "0") == "1")

    def __post_init__(self) -> None:
        self.llm_base_url = self.llm_base_url.rstrip("/")
        if not self.llm_api_key and self.llm_is_sarvam:
            self.llm_api_key = self.sarvam_api_key

    @property
    def llm_is_sarvam(self) -> bool:
        from urllib.parse import urlparse

        host = urlparse(self.llm_base_url).hostname or ""
        return host == "sarvam.ai" or host.endswith(".sarvam.ai")


settings = Settings()
