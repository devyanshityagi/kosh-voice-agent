"""Synthetic voice call against a running server, end to end through real speech.

Each caller line is synthesised with Bulbul as 16 kHz PCM (a different voice from the
agent) and sent the way the browser sends a VAD utterance. The script measures, per turn,
the time from the end of the caller's audio to the first audio byte of the reply, checks
the transcript, and tests one barge-in. The agent's replies can be saved as WAV files.

    python tests/sim_call.py                          # local server
    python tests/sim_call.py --out C:\\path\\to\\folder   # also save the agent's audio
    python tests/sim_call.py --url wss://<your-app>.onrender.com/ws

Needs SARVAM_API_KEY (for synthesising the caller). The measured latency excludes the
browser's end-of-speech wait (about 0.6 s) and the caller's network.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import struct
import sys
import time
import wave
from pathlib import Path

import httpx
import websockets

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings  # noqa: E402
from app.sarvam import SarvamClient  # noqa: E402

CALLER_VOICE = ("bulbul:v4-flash", "shubh_enhi_banking")
CALL = [
    ("en-IN", "Hi. I'm looking for a credit card. I shop online a lot, around thirty thousand rupees a month."),
    ("en-IN", "I'm salaried. I take home about eighty thousand a month."),
    ("hi-IN", "अच्छा, इसकी annual fee कितनी है?"),
    ("en-IN", "What happens if I pay my bill late?"),  # barge-in test: interrupted after the first audio
    ("en-IN", "Sorry to cut you off. Does applying affect my credit score?"),
    ("en-IN", "Okay. Please call me back tomorrow at eleven in the morning. My name is Test User, and my number is 9876543210."),
    ("en-IN", "Yes, that's right. I consent."),
]
BARGE_IN_AT = 3  # index in CALL whose reply gets interrupted


async def synthesize(client: SarvamClient, lang: str, text: str) -> bytes:
    model, speaker = CALLER_VOICE
    chunks = [c async for c in client.tts_stream(text, lang, speaker, model)]
    silence = b"\x00\x00" * int(16000 * 0.3)  # like the VAD's pre-speech pad
    return silence + b"".join(chunks) + silence


async def wait_turn_start(ws, events: list) -> int:
    while True:
        msg = await recv(ws, events)
        if isinstance(msg, dict) and msg.get("type") == "turn_start" and msg.get("source") in ("audio", "text"):
            return msg["turn"]


async def recv(ws, events: list, timeout: float = 60.0):
    raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
    if isinstance(raw, bytes):
        n = struct.unpack(">I", raw[:4])[0]
        header = json.loads(raw[4:4 + n])
        return (header, raw[4 + n:])
    msg = json.loads(raw)
    events.append(msg)
    return msg


async def run(url: str, out: Path | None) -> int:
    settings.tts_sample_rate = 16000  # caller audio is sent at 16 kHz, like the browser
    settings.tts_pace = 1.0
    async with httpx.AsyncClient(timeout=30.0) as http:
        client = SarvamClient(http)
        print("Synthesising caller audio…")
        caller_audio = [await synthesize(client, lang, text) for lang, text in CALL]

    events: list[dict] = []
    rows = []
    async with websockets.connect(url, max_size=None) as ws:
        await ws.send(json.dumps({"type": "start", "language": "auto", "voice": "female"}))
        greeting_audio = bytearray()
        while True:
            msg = await recv(ws, events)
            if isinstance(msg, tuple):
                greeting_audio += msg[1]
            elif msg.get("type") == "turn_end":
                break
        print(f"Greeting: {len(greeting_audio) / 2 / 24000:.1f} s of audio")
        if out:
            save_wav(out / "turn01_greeting.wav", bytes(greeting_audio))

        for i, ((lang, line), audio) in enumerate(zip(CALL, caller_audio)):
            await asyncio.sleep(0.5)
            t_sent = time.perf_counter()
            await ws.send(audio)
            turn = await wait_turn_start(ws, events)
            first_audio = None
            reply_audio = bytearray()
            texts, tools, transcript, metrics = [], [], "", {}
            barged = False
            frames_after_barge = 0
            while True:
                msg = await recv(ws, events)
                if isinstance(msg, tuple):
                    header, pcm = msg
                    if header["turn"] != turn:
                        continue
                    if barged:
                        frames_after_barge += 1
                        continue
                    if first_audio is None:
                        first_audio = time.perf_counter() - t_sent
                    reply_audio += pcm
                    if i == BARGE_IN_AT and len(reply_audio) > 24000 * 2 * 0.8:  # interrupt 0.8 s in
                        await ws.send(json.dumps({"type": "barge_in", "turn": turn, "heard_seq": header["seq"]}))
                        barged = True
                        t_barge = time.perf_counter()
                    continue
                kind = msg.get("type")
                if kind == "transcript" and msg.get("turn") == turn:
                    transcript = msg["text"]
                elif kind == "agent_text" and msg.get("turn") == turn:
                    texts.append(msg["text"])
                elif kind == "tool":
                    tools.append(msg["name"])
                elif kind == "lead":
                    tools.append(f"lead:{msg['lead'].get('reference_id')}")
                elif kind == "error":
                    print("  ERROR:", msg.get("message"))
                elif kind == "turn_end" and msg.get("turn") == turn:
                    metrics = msg.get("metrics", {})
                    break
                elif kind == "state" and barged and msg.get("state") == "listening":
                    await asyncio.sleep(0.3)  # catch any audio still in flight
                    break
                elif kind == "session_end":
                    break
            if out:
                save_wav(out / f"turn{turn:02d}_agent.wav", bytes(reply_audio))
            row = {
                "turn": turn, "said": line, "heard": transcript, "reply": " ".join(texts), "tools": tools,
                "first_audio_s": round(first_audio, 2) if first_audio else None,
                "stt_ms": metrics.get("stt_ms"), "llm_first_token_ms": metrics.get("llm_first_token_ms"),
                "first_sentence_ms": metrics.get("first_sentence_ms"),
                "server_first_audio_ms": metrics.get("voice_to_voice_ms"),
            }
            if barged:
                row["barge_in"] = f"stopped; {frames_after_barge} stale frames after barge-in, state change {time.perf_counter() - t_barge:.2f}s"
            rows.append(row)
            print(json.dumps(row, ensure_ascii=False, indent=1))
            if any(e.get("type") == "session_end" for e in events):
                break
        await ws.send(json.dumps({"type": "end"}))

    lat = sorted(r["first_audio_s"] for r in rows if r["first_audio_s"])
    if lat:
        print(f"\nFirst reply audio after caller audio sent: median {lat[len(lat) // 2]:.2f} s, max {lat[-1]:.2f} s "
              f"(add ~0.6 s VAD end-of-speech wait for the caller's experience)")

    def median(key: str) -> int | None:
        vals = sorted(r[key] for r in rows if r.get(key) is not None)
        return vals[len(vals) // 2] if vals else None

    keys = ("stt_ms", "llm_first_token_ms", "first_sentence_ms", "server_first_audio_ms")
    print("Server-side medians: " + ", ".join(f"{k} {median(k)}" for k in keys))
    return 0


def save_wav(path: Path, pcm: bytes, rate: int = 24000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default="ws://127.0.0.1:7860/ws")
    parser.add_argument("--out", type=Path, help="folder to save the agent's audio as WAV files")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    return asyncio.run(run(args.url, args.out))


if __name__ == "__main__":
    raise SystemExit(main())
