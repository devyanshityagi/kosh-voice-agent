"""Offline tests of the call loop (VoiceSession) with a fake WebSocket and fake Sarvam APIs.

Covers turn numbering, streaming audio frames, tool calls in history, barge-in while
speaking, and words merged across an interruption. No network access needed.
Run from the project root:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import asyncio
import json
import struct
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.sarvam import SarvamError  # noqa: E402
from app.session import VoiceSession  # noqa: E402


class FakeWS:
    def __init__(self) -> None:
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.json: list[dict] = []
        self.audio: list[tuple[dict, bytes]] = []
        self.closed = False

    async def receive(self) -> dict:
        return await self.inbox.get()

    async def send_text(self, text: str) -> None:
        self.json.append(json.loads(text))

    async def send_bytes(self, data: bytes) -> None:
        n = struct.unpack(">I", data[:4])[0]
        self.audio.append((json.loads(data[4:4 + n]), data[4 + n:]))

    async def close(self, code: int = 1000) -> None:
        self.closed = True

    def push(self, obj: dict) -> None:
        self.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps(obj)})

    def push_audio(self, pcm: bytes) -> None:
        self.inbox.put_nowait({"type": "websocket.receive", "bytes": pcm})

    def disconnect(self) -> None:
        self.inbox.put_nowait({"type": "websocket.disconnect"})


class FakeSarvam:
    """transcripts: audio length in bytes -> (text, delay). replies: one script per LLM call."""

    def __init__(self, transcripts: dict[int, tuple[str, float]] | None = None, replies: list | None = None):
        self.transcripts = transcripts or {}
        self.replies = list(replies or [])
        self.llm_calls: list[list[dict]] = []

    async def transcribe(self, pcm: bytes, sample_rate: int, language_code: str = "unknown") -> dict:
        text, delay = self.transcripts[len(pcm)]
        await asyncio.sleep(delay)
        if isinstance(text, Exception):
            raise text
        return {"transcript": text, "language_code": "en-IN", "language_probability": 0.95}

    async def tts_stream(self, text: str, language_code: str, speaker: str, model: str):
        for _ in range(2):
            await asyncio.sleep(0.005)
            yield b"\x01\x00" * 2400  # 100 ms of 24 kHz PCM

    async def chat_stream(self, messages, tools, session_id):
        self.llm_calls.append([dict(m) for m in messages])
        script = self.replies.pop(0)
        if isinstance(script, Exception):
            raise script
        calls = []
        for item in script:
            if item[0] == "text":
                await asyncio.sleep(item[2] if len(item) > 2 else 0.005)
                yield ("text", item[1])
            else:
                calls.append({"id": f"call_{len(self.llm_calls)}", "name": item[1], "arguments": json.dumps(item[2])})
        yield ("done", {"tool_calls": calls, "finish_reason": "tool_calls" if calls else "stop"})


def pcm(seconds: float) -> bytes:
    return b"\x00\x00" * int(16000 * seconds)


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def start(self, fake: FakeSarvam) -> tuple[VoiceSession, FakeWS, asyncio.Task]:
        ws = FakeWS()
        session = VoiceSession(ws, None, "test")  # type: ignore[arg-type]
        session.sarvam = fake  # type: ignore[assignment]
        task = asyncio.create_task(session.run())
        ws.push({"type": "start", "language": "en-IN", "voice": "female"})
        await self.wait_for(ws, lambda m: m["type"] == "turn_end" and m["turn"] == 1)
        return session, ws, task

    async def stop(self, ws: FakeWS, task: asyncio.Task) -> None:
        ws.disconnect()
        await asyncio.wait_for(task, 5)

    async def wait_for(self, ws: FakeWS, pred, timeout: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for m in ws.json:
                if pred(m):
                    return m
            await asyncio.sleep(0.005)
        self.fail("timed out; messages so far: " + json.dumps(ws.json, ensure_ascii=False)[-1500:])

    async def test_greeting_then_typed_turn(self):
        fake = FakeSarvam(replies=[[("text", "Great choice. "), ("text", "Kosh Cashback Plus gives 5% online.")]])
        session, ws, task = await self.start(fake)
        self.assertEqual(ws.json[0]["type"], "ready")
        self.assertTrue(any(h["turn"] == 1 for h, _ in ws.audio), "greeting audio")

        ws.push({"type": "text", "text": "I shop online a lot"})
        await self.wait_for(ws, lambda m: m["type"] == "turn_end" and m["turn"] == 2)
        await self.stop(ws, task)

        kinds = [m["type"] for m in ws.json if m.get("turn") == 2 and m["type"] in ("turn_start", "transcript", "agent_text")]
        self.assertEqual(kinds[:2], ["turn_start", "transcript"])
        self.assertEqual([m["seq"] for m in ws.json if m["type"] == "agent_text" and m["turn"] == 2], [1, 2])
        self.assertEqual({h["seq"] for h, _ in ws.audio if h["turn"] == 2}, {1, 2})
        self.assertEqual(session.history[-2], {"role": "user", "content": "I shop online a lot"})
        self.assertEqual(session.history[-1]["content"], "Great choice. Kosh Cashback Plus gives 5% online.")

    async def test_llm_failure_still_ends_the_turn(self):
        # A rejected key (403) must not leave clients waiting: error, turn_end, then listening.
        fake = FakeSarvam(replies=[SarvamError("Invalid key", status=403), [("text", "Kosh Freedom has no annual fee.")]])
        session, ws, task = await self.start(fake)
        ws.push({"type": "text", "text": "Is there a card with no fee?"})
        end = await self.wait_for(ws, lambda m: m["type"] == "turn_end" and m["turn"] == 2)
        await self.wait_for(ws, lambda m: m["type"] == "state" and m["state"] == "listening" and m["turn"] == 2)
        self.assertEqual(end["metrics"], {"error": True})  # the typed words were committed: keep the row
        self.assertTrue(any(m["type"] == "error" for m in ws.json))
        self.assertFalse(any(h["turn"] == 2 for h, _ in ws.audio), "no trouble line on a 403")
        ws.push({"type": "text", "text": "Is there a card with no fee?"})  # the call carries on
        await self.wait_for(ws, lambda m: m["type"] == "turn_end" and m["turn"] == 3)
        await self.stop(ws, task)
        self.assertEqual(session.history[-1]["content"], "Kosh Freedom has no annual fee.")

    async def test_silent_end_call_still_says_goodbye(self):
        fake = FakeSarvam(replies=[[("tool", "end_call", {})]])
        session, ws, task = await self.start(fake)
        ws.push({"type": "text", "text": "That's all, thank you"})
        end = await self.wait_for(ws, lambda m: m["type"] == "session_end")
        await self.stop(ws, task)
        self.assertEqual(end["reason"], "goodbye")
        said = [m["text"] for m in ws.json if m["type"] == "agent_text" and m["turn"] == 2]
        self.assertEqual(said, ["Thank you for calling Kosh Bank. Have a great day!"])
        self.assertTrue(any(h["turn"] == 2 for h, _ in ws.audio), "the goodbye is spoken")

    async def test_stt_failure_ends_the_turn_as_empty(self):
        fake = FakeSarvam(transcripts={len(pcm(1.0)): (SarvamError("Upstream error", status=500), 0.01)})
        session, ws, task = await self.start(fake)
        ws.push_audio(pcm(1.0))
        end = await self.wait_for(ws, lambda m: m["type"] == "turn_end" and m["turn"] == 2)
        await self.stop(ws, task)
        self.assertEqual(end["metrics"], {"error": True, "empty": True})  # the browser drops the "…" row
        self.assertTrue(any(h["turn"] == 2 for h, _ in ws.audio), "a short apology is spoken")
        self.assertEqual(session.carry, [])

    async def test_tool_call_is_recorded_in_history(self):
        fake = FakeSarvam(replies=[
            [("tool", "recommend_cards", {"primary_spend_categories": ["online_shopping"], "monthly_spend_inr": 30000})],
            [("text", "I'd suggest Kosh Cashback Plus.")],
        ])
        session, ws, task = await self.start(fake)
        ws.push({"type": "text", "text": "Which card for online shopping?"})
        await self.wait_for(ws, lambda m: m["type"] == "turn_end" and m["turn"] == 2)
        await self.stop(ws, task)

        roles = [m["role"] for m in session.history[-4:]]
        self.assertEqual(roles, ["user", "assistant", "tool", "assistant"])
        call = session.history[-3]["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "recommend_cards")
        self.assertEqual(session.history[-2]["tool_call_id"], call["id"])
        self.assertIn("top_recommendations", json.loads(session.history[-2]["content"]))
        self.assertTrue(any(m["type"] == "tool" and m["name"] == "recommend_cards" for m in ws.json))
        # the second LLM call saw the tool result
        self.assertEqual(fake.llm_calls[1][-1]["role"], "tool")

    async def test_barge_in_keeps_only_what_was_heard(self):
        fake = FakeSarvam(replies=[[("text", "First sentence. "), ("text", "Second sentence. ", 0.05), ("text", "Third sentence. ", 0.5)]])
        session, ws, task = await self.start(fake)
        ws.push({"type": "text", "text": "Tell me about Voyager"})
        await self.wait_for(ws, lambda m: m["type"] == "agent_text" and m["turn"] == 2 and m["seq"] == 2)
        ws.push({"type": "barge_in", "turn": 2, "heard_seq": 1})
        await self.wait_for(ws, lambda m: m["type"] == "state" and m["state"] == "listening" and m["turn"] == 2)
        await asyncio.sleep(0.05)
        await self.stop(ws, task)

        self.assertEqual(session.history[-1], {"role": "assistant", "content": "First sentence. …"})
        self.assertFalse(any(m["type"] == "turn_end" and m["turn"] == 2 for m in ws.json))

    async def test_words_merged_when_caller_continues_during_transcription(self):
        fake = FakeSarvam(
            transcripts={len(pcm(1.0)): ("I want a card", 0.3), len(pcm(1.5)): ("for travel", 0.02)},
            replies=[[("text", "Kosh Voyager suits travel.")]],
        )
        session, ws, task = await self.start(fake)
        ws.push_audio(pcm(1.0))
        await self.wait_for(ws, lambda m: m["type"] == "turn_start" and m["turn"] == 2)
        ws.push({"type": "barge_in", "turn": 2, "heard_seq": 0})  # caller kept talking
        ws.push_audio(pcm(1.5))
        await self.wait_for(ws, lambda m: m["type"] == "turn_end" and m["turn"] == 3)
        await self.stop(ws, task)

        transcript = next(m for m in ws.json if m["type"] == "transcript" and m["turn"] == 3)
        self.assertEqual(transcript["text"], "I want a card for travel")
        self.assertEqual(transcript["merged_turns"], [2])
        users = [m["content"] for m in session.history if m["role"] == "user"]
        self.assertEqual(users[-1], "I want a card for travel")
        self.assertNotIn("I want a card", users[:-1])
        self.assertEqual(len(fake.llm_calls), 1)

    async def test_new_turn_resends_thinking_state(self):
        # Second utterance arrives while the first is still being transcribed, with no
        # barge_in in between: the new turn must still announce "thinking" for itself.
        fake = FakeSarvam(
            transcripts={len(pcm(1.0)): ("I want a card", 0.3), len(pcm(1.5)): ("for travel", 0.02)},
            replies=[[("text", "Kosh Voyager suits travel.")]],
        )
        session, ws, task = await self.start(fake)
        ws.push_audio(pcm(1.0))
        await self.wait_for(ws, lambda m: m["type"] == "state" and m["state"] == "thinking" and m["turn"] == 2)
        ws.push_audio(pcm(1.5))
        await self.wait_for(ws, lambda m: m["type"] == "state" and m["state"] == "thinking" and m["turn"] == 3)
        transcript = await self.wait_for(ws, lambda m: m["type"] == "transcript" and m["turn"] == 3)
        await self.wait_for(ws, lambda m: m["type"] == "turn_end" and m["turn"] == 3)
        await self.stop(ws, task)
        self.assertEqual(transcript["text"], "I want a card for travel")
        self.assertEqual(transcript["merged_turns"], [2])

    async def test_unheard_reply_hands_words_to_next_turn(self):
        fake = FakeSarvam(
            transcripts={len(pcm(1.0)): ("Tell me about lounges", 0.01), len(pcm(1.5)): ("on the Voyager card", 0.01)},
            replies=[[("text", "Sure, ", 0.4), ("text", "lounges are great.")], [("text", "Voyager has eight domestic lounge visits.")]],
        )
        session, ws, task = await self.start(fake)
        ws.push_audio(pcm(1.0))
        await self.wait_for(ws, lambda m: m["type"] == "transcript" and m["turn"] == 2)
        ws.push({"type": "barge_in", "turn": 2, "heard_seq": 0})
        ws.push_audio(pcm(1.5))
        await self.wait_for(ws, lambda m: m["type"] == "turn_end" and m["turn"] == 3)
        await self.stop(ws, task)

        transcript = next(m for m in ws.json if m["type"] == "transcript" and m["turn"] == 3)
        self.assertEqual(transcript["text"], "Tell me about lounges on the Voyager card")
        self.assertEqual(transcript["merged_turns"], [2])
        contents = [m.get("content") for m in session.history]
        self.assertNotIn("…", contents)
        self.assertEqual(session.history[-2]["content"], "Tell me about lounges on the Voyager card")

    async def test_empty_transcript_reports_turn_end(self):
        fake = FakeSarvam(transcripts={len(pcm(0.8)): ("", 0.01)})
        session, ws, task = await self.start(fake)
        ws.push_audio(pcm(0.8))
        end = await self.wait_for(ws, lambda m: m["type"] == "turn_end" and m["turn"] == 2)
        await self.stop(ws, task)
        self.assertTrue(end["metrics"]["empty"])
        self.assertEqual(len(session.history), 2)  # just the greeting exchange

    async def test_short_audio_is_ignored(self):
        fake = FakeSarvam()
        session, ws, task = await self.start(fake)
        ws.push_audio(pcm(0.1))
        await asyncio.sleep(0.1)
        await self.stop(ws, task)
        self.assertFalse(any(m["type"] == "turn_start" and m["turn"] == 2 for m in ws.json))

    async def test_reply_language_note_follows_latest_message(self):
        # Each LLM request names the reply language on the latest customer message only,
        # so an English question after a Hindi turn is answered in English. History stays clean.
        fake = FakeSarvam(replies=[[("text", "Joining fee ₹499 है।")], [("text", "A late fee applies after 3 days.")]])
        ws = FakeWS()
        session = VoiceSession(ws, None, "test")  # type: ignore[arg-type]
        session.sarvam = fake  # type: ignore[assignment]
        task = asyncio.create_task(session.run())
        ws.push({"type": "start", "language": "auto", "voice": "female"})
        await self.wait_for(ws, lambda m: m["type"] == "turn_end" and m["turn"] == 1)
        ws.push({"type": "text", "text": "इसकी annual fee कितनी है?"})
        await self.wait_for(ws, lambda m: m["type"] == "turn_end" and m["turn"] == 2)
        ws.push({"type": "text", "text": "What happens if I pay late?"})
        await self.wait_for(ws, lambda m: m["type"] == "turn_end" and m["turn"] == 3)
        await self.stop(ws, task)

        hindi_call, english_call = fake.llm_calls[-2], fake.llm_calls[-1]
        self.assertTrue(hindi_call[-1]["content"].startswith("इसकी annual fee कितनी है?\n\n"))
        self.assertIn("reply in Hinglish", hindi_call[-1]["content"])
        self.assertTrue(english_call[-1]["content"].endswith("reply in English.]"))
        self.assertEqual(sum("Call system note" in m["content"] for m in english_call if m["role"] == "user"), 1)
        self.assertFalse(any("Call system note" in str(m.get("content")) for m in session.history))


if __name__ == "__main__":
    unittest.main()
