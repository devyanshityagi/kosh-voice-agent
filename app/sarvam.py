"""Thin async clients for the Sarvam APIs used by the agent.

* Speech-to-text: Saaras v4, REST (one request per VAD-segmented utterance)
* Text-to-speech: Bulbul v4 Flash, HTTP streaming, raw 16-bit PCM
* LLM: Sarvam-105B (conversational variant), OpenAI-compatible streaming chat
  completions with tool calling
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import time
import wave
from collections.abc import AsyncIterator
from typing import Any

import httpx

from .config import settings

log = logging.getLogger("kosh.sarvam")

# Optional Saaras v4 keyterm biasing (max 50 terms, 64 chars each). Off by default: in live
# tests (Dec 2026) it inserted listed terms into unrelated speech ("around thirty thousand
# rupees" came back as "around Kosh Miles, a lakh", which changed the recommendation),
# while without it the only slip was "Kosh" spelled "Kosha", which the LLM absorbs.
STT_KEYTERMS: list[str] = []


class SarvamError(Exception):
    def __init__(self, message: str, status: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


def pcm16_to_wav(pcm: bytes, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
    return buf.getvalue()


def _strip_wav_header(data: bytes) -> bytes:
    """Return the payload after the 'data' chunk of a RIFF/WAV byte string."""
    offset = 12
    while offset + 8 <= len(data):
        chunk_id = data[offset:offset + 4]
        size = int.from_bytes(data[offset + 4:offset + 8], "little")
        if chunk_id == b"data":
            return data[offset + 8:]
        offset += 8 + size
    return data[44:]


def _error_from_response(status: int, body: bytes) -> SarvamError:
    try:
        payload = json.loads(body.decode("utf-8", "ignore"))
        err = payload.get("error", payload)
        return SarvamError(str(err.get("message", payload))[:300], status, err.get("code"))
    except Exception:
        return SarvamError(body[:300].decode("utf-8", "ignore"), status)


class SarvamClient:
    def __init__(self, http: httpx.AsyncClient):
        self.http = http
        self.base = settings.sarvam_base_url.rstrip("/")

    @property
    def _headers(self) -> dict[str, str]:
        if not settings.sarvam_api_key:
            raise SarvamError("SARVAM_API_KEY is not configured", 500, "config")
        return {"api-subscription-key": settings.sarvam_api_key}

    # ------------------------------------------------------------------ STT
    async def transcribe(self, pcm16: bytes, sample_rate: int = 16000, language_code: str = "unknown") -> dict[str, Any]:
        data = {
            "model": settings.stt_model,
            "mode": settings.stt_mode,
            "language_code": language_code or "unknown",
        }
        if STT_KEYTERMS:
            data["keyterms"] = json.dumps(STT_KEYTERMS)
        files = {"file": ("speech.wav", pcm16_to_wav(pcm16, sample_rate), "audio/wav")}
        for attempt in range(2):
            resp = await self.http.post(f"{self.base}/speech-to-text", headers=self._headers, data=data, files=files, timeout=20.0)
            if resp.status_code == 200:
                body = resp.json()
                return {
                    "transcript": (body.get("transcript") or "").strip(),
                    "language_code": body.get("language_code"),
                    "language_probability": body.get("language_probability"),
                }
            if resp.status_code in (429, 500, 503) and attempt == 0:
                await asyncio.sleep(0.4)
                continue
            raise _error_from_response(resp.status_code, resp.content)
        raise SarvamError("speech-to-text failed")

    # ------------------------------------------------------------------ TTS
    async def tts_stream(self, text: str, language_code: str, speaker: str, model: str) -> AsyncIterator[bytes]:
        """Yield raw little-endian 16-bit mono PCM at settings.tts_sample_rate as it is generated."""
        payload = {
            "text": text,
            "language_code": language_code,
            "speaker": speaker,
            "model": model,
            "speech_sample_rate": settings.tts_sample_rate,
            "output_audio_codec": "linear16",
            "enable_preprocessing": True,
            "pace": settings.tts_pace,
        }
        timeout = httpx.Timeout(30.0, connect=10.0)
        async with self.http.stream("POST", f"{self.base}/text-to-speech/stream", headers=self._headers, json=payload, timeout=timeout) as resp:
            if resp.status_code != 200:
                raise _error_from_response(resp.status_code, await resp.aread())
            carry = b""
            header_checked = False
            async for chunk in resp.aiter_bytes():
                if not chunk:
                    continue
                data = carry + chunk
                carry = b""
                if not header_checked:
                    if len(data) < 44:
                        carry = data
                        continue
                    if data[:4] == b"RIFF":
                        data = _strip_wav_header(data)
                    header_checked = True
                if len(data) % 2:
                    carry, data = data[-1:], data[:-1]
                if data:
                    yield data
            if carry and not header_checked and carry[:4] != b"RIFF":
                yield carry[: len(carry) - (len(carry) % 2)]

    # ------------------------------------------------------------------ LLM
    async def chat_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        session_id: str,
    ) -> AsyncIterator[tuple[str, Any]]:
        """Stream ("text", delta) events, then one ("done", {...}) with any tool calls."""
        payload: dict[str, Any] = {
            "model": settings.llm_model,
            "messages": messages,
            "stream": True,
            "temperature": settings.llm_temperature,
            "max_tokens": settings.llm_max_tokens,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
            payload["parallel_tool_calls"] = False
        url = settings.llm_base_url + "/chat/completions"
        headers = {"Content-Type": "application/json"}
        if settings.llm_is_sarvam:
            headers["api-subscription-key"] = settings.llm_api_key or ""
            headers["x-session-affinity"] = session_id  # routes turns together so cached prefixes are reused
        else:
            headers["Authorization"] = f"Bearer {settings.llm_api_key}"

        tool_calls: dict[int, dict[str, Any]] = {}
        finish_reason = None
        started = time.perf_counter()
        emitted = False
        for attempt in range(2):
            try:
                async with self.http.stream("POST", url, headers=headers, json=payload, timeout=httpx.Timeout(45.0, connect=10.0)) as resp:
                    if resp.status_code != 200:
                        err = _error_from_response(resp.status_code, await resp.aread())
                        if resp.status_code in (429, 502, 503) and attempt == 0:
                            await asyncio.sleep(0.5)
                            continue
                        raise err
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        for choice in chunk.get("choices") or []:
                            delta = choice.get("delta") or {}
                            content = delta.get("content")
                            if content:
                                emitted = True
                                yield ("text", content)
                            for tc in delta.get("tool_calls") or []:
                                idx = tc.get("index", 0)
                                slot = tool_calls.setdefault(idx, {"id": None, "name": "", "arguments": ""})
                                if tc.get("id"):
                                    slot["id"] = tc["id"]
                                fn = tc.get("function") or {}
                                if fn.get("name"):
                                    slot["name"] += fn["name"]
                                if fn.get("arguments"):
                                    slot["arguments"] += fn["arguments"]
                            if choice.get("finish_reason"):
                                finish_reason = choice["finish_reason"]
                break
            except httpx.TransportError as exc:
                if attempt == 0 and not emitted and not tool_calls:
                    await asyncio.sleep(0.3)
                    continue
                raise SarvamError(f"LLM connection failed: {exc}") from exc

        calls = []
        for idx in sorted(tool_calls):
            slot = tool_calls[idx]
            if not slot["name"]:
                continue
            calls.append({"id": slot["id"] or f"call_{idx}_{int(started * 1000) % 100000}", "name": slot["name"], "arguments": slot["arguments"] or "{}"})
        yield ("done", {"tool_calls": calls, "finish_reason": finish_reason})
