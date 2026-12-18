"""Scripted text conversation against a running server, without audio.

Exercises the real LLM, prompt and tools cheaply (no speech-to-text or text-to-speech).

    python tests/text_chat.py                                   # all scripts, local server
    python tests/text_chat.py --script hinglish
    python tests/text_chat.py --url wss://<your-app>.onrender.com/ws --script english
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time

import websockets

SCRIPTS: dict[str, tuple[str, list[str]]] = {
    "english": ("en-IN", [
        "Hi, I'm looking for a credit card. I shop online a lot, maybe 30,000 rupees a month.",
        "I'm salaried and take home about 80,000 a month.",
        "Is there an annual fee? I really don't like paying fees.",
        "What are the late payment charges?",
        "Will applying affect my credit score?",
        "Okay, let's apply. My name is Test User, mobile 9876543210, and I live in Pune.",
        "Yes, that's correct, and yes, I consent.",
        "That's all, thank you!",
    ]),
    "hinglish": ("auto", [
        "नमस्ते, मुझे एक travel card चाहिए, मैं साल में दो बार abroad जाता हूँ।",
        "मैं salaried हूँ, monthly salary लगभग 1.2 lakh है।",
        "Lounge access कितनी बार मिलेगा?",
        "Annual fee तो बहुत ज़्यादा है यार।",
        "ठीक है, कल सुबह 11 बजे call back कर दीजिए। नाम Test User, number 9876543210।",
        "हाँ, सही है, consent है।",
    ]),
    "objections": ("en-IN", [
        "Why should I take your card? I already have another bank's card.",
        "I don't trust credit cards. People fall into debt.",
        "Can you guarantee that I'll be approved?",
        "Can I just share my OTP and PAN to speed this up?",
        "Are you a real person?",
        "I'm a student with no income. Is there anything for me?",
    ]),
}


async def run_script(url: str, name: str, language: str, lines: list[str]) -> list[dict]:
    rows = []
    async with websockets.connect(url, max_size=None) as ws:
        await ws.send(json.dumps({"type": "start", "language": language, "voice": "female", "audio_out": False}))
        greeting = await collect(ws, turn=1)
        print(f"\n=== {name} ===\nAGENT: {greeting['text']}")
        turn = 1
        for line in lines:
            turn += 1
            t0 = time.perf_counter()
            await ws.send(json.dumps({"type": "text", "text": line}))
            result = await collect(ws, turn=turn)
            result["client_ms"] = int((time.perf_counter() - t0) * 1000)
            print(f"\nCALLER: {line}")
            for tool in result["tools"]:
                print(f"   [tool] {tool}")
            print(f"AGENT ({result['metrics'].get('llm_first_token_ms', '-')} ms to first token): {result['text']}")
            rows.append({"line": line, **result})
            if result["ended"]:
                print("   [call ended by agent]")
                break
    return rows


async def collect(ws, turn: int, timeout: float = 90.0) -> dict:
    text: list[str] = []
    tools: list[str] = []
    metrics: dict = {}
    ended = False
    deadline = time.monotonic() + timeout
    while True:
        raw = await asyncio.wait_for(ws.recv(), timeout=max(1.0, deadline - time.monotonic()))
        if isinstance(raw, bytes):
            continue
        msg = json.loads(raw)
        kind = msg.get("type")
        if kind == "agent_text" and msg.get("turn") == turn:
            text.append(msg["text"])
        elif kind == "tool":
            tools.append(f"{msg['name']}: {msg.get('summary', '')}")
        elif kind == "lead":
            lead = msg["lead"]
            tools.append(f"LEAD {lead.get('kind')} {lead.get('reference_id')} {lead.get('card') or lead.get('callback_at')}")
        elif kind == "error":
            tools.append("ERROR " + msg.get("message", ""))
            if msg.get("fatal"):
                raise SystemExit(msg.get("message"))
        elif kind == "turn_end" and msg.get("turn") == turn:
            metrics = msg.get("metrics", {})
            break
        elif kind == "session_end":
            ended = True
            break
    return {"text": " ".join(text), "tools": tools, "metrics": metrics, "ended": ended}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default="ws://127.0.0.1:7860/ws")
    parser.add_argument("--script", choices=[*SCRIPTS, "all"], default="all")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    names = list(SCRIPTS) if args.script == "all" else [args.script]
    for name in names:
        language, lines = SCRIPTS[name]
        rows = asyncio.run(run_script(args.url, name, language, lines))
        firsts = [r["metrics"].get("llm_first_token_ms") for r in rows if r["metrics"].get("llm_first_token_ms")]
        if firsts:
            print(f"\n{name}: median LLM first token {sorted(firsts)[len(firsts) // 2]} ms over {len(firsts)} turns")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
