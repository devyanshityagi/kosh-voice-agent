"""One voice call = one VoiceSession (one WebSocket).

Pipeline per customer turn:
  utterance PCM (browser VAD) -> Saaras v4 STT -> Sarvam-105B (streaming, tools)
  -> sentence chunker -> Bulbul v4 Flash streaming TTS -> PCM frames to the browser

Barge-in: the browser stops playback the moment the caller starts speaking and
sends `barge_in` with the last sentence it actually played. We cancel the running
turn and keep only what the caller heard in the conversation history.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import struct
import time
import uuid
from collections import OrderedDict
from typing import Any

import httpx
from fastapi import WebSocket, WebSocketDisconnect

from . import agent
from .config import settings
from .sarvam import SarvamClient, SarvamError
from .text_utils import (
    TTS_LANGUAGES,
    SentenceChunker,
    clean_for_tts,
    detect_script_language,
    normalize_language,
)

log = logging.getLogger("kosh.session")

MAX_LLM_STEPS = 4
MIN_AUDIO_FRAME_BYTES = 4800  # 100 ms of 24 kHz 16-bit mono
INPUT_SAMPLE_RATE = 16000


def _ms(since: float) -> int:
    return int((time.perf_counter() - since) * 1000)


class TTSCache:
    """Tiny LRU for fixed lines (greetings, apologies) so they start instantly."""

    def __init__(self, max_items: int = 48):
        self.items: OrderedDict[tuple, list[bytes]] = OrderedDict()
        self.max_items = max_items

    def get(self, key: tuple) -> list[bytes] | None:
        if key in self.items:
            self.items.move_to_end(key)
            return self.items[key]
        return None

    def put(self, key: tuple, chunks: list[bytes]) -> None:
        self.items[key] = chunks
        self.items.move_to_end(key)
        while len(self.items) > self.max_items:
            self.items.popitem(last=False)


TTS_CACHE = TTSCache()


class TurnSpeaker:
    """Synthesises sentences concurrently (max 2 in flight) but delivers them strictly in order."""

    def __init__(self, session: "VoiceSession", turn: int):
        self.session = session
        self.turn = turn
        self.items: asyncio.Queue = asyncio.Queue()
        self.sem = asyncio.Semaphore(2)
        self.synth_tasks: list[asyncio.Task] = []
        self.seq = 0
        self.sent: list[tuple[int, str]] = []
        self.first_audio_at: float | None = None
        self.first_text_at: float | None = None  # first sentence handed to TTS
        self.tts_errors = 0
        self.runner = asyncio.create_task(self._run())

    def say(self, text: str, cacheable: bool = False) -> None:
        text = clean_for_tts(text)
        if not text or not re.search(r"\w", text):
            return
        self.seq += 1
        if self.first_text_at is None:
            self.first_text_at = time.perf_counter()
        lang = self.session.tts_language_for(text)
        out: asyncio.Queue = asyncio.Queue()
        if self.session.audio_out:
            self.synth_tasks.append(asyncio.create_task(self._synth(text, lang, out, cacheable)))
        else:
            out.put_nowait(None)
        self.items.put_nowait((self.seq, text, lang, out))

    async def _synth(self, text: str, lang: str, out: asyncio.Queue, cacheable: bool) -> None:
        model, speaker = agent.voice_for(self.session.voice, lang)
        key = (text, model, speaker, lang, settings.tts_sample_rate)
        try:
            cached = TTS_CACHE.get(key)
            if cached:
                for chunk in cached:
                    out.put_nowait(chunk)
                return
            chunks: list[bytes] = []
            async with self.sem:
                async for pcm in self.session.sarvam.tts_stream(text, lang, speaker, model):
                    chunks.append(pcm)
                    out.put_nowait(pcm)
            if cacheable and chunks:
                TTS_CACHE.put(key, chunks)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # keep the call alive; the text is still shown on screen
            self.tts_errors += 1
            log.warning("TTS failed (%s/%s): %s", lang, speaker, exc)
        finally:
            out.put_nowait(None)

    async def _run(self) -> None:
        while True:
            item = await self.items.get()
            if item is None:
                return
            seq, text, lang, out = item
            await self.session.send_json({"type": "agent_text", "turn": self.turn, "seq": seq, "text": text, "lang": lang})
            self.sent.append((seq, text))
            buf = bytearray()
            while True:
                pcm = await out.get()
                if pcm is None:
                    break
                buf.extend(pcm)
                if len(buf) >= MIN_AUDIO_FRAME_BYTES:
                    await self._send(seq, bytes(buf))
                    buf.clear()
            if buf:
                await self._send(seq, bytes(buf))

    async def _send(self, seq: int, pcm: bytes) -> None:
        if self.first_audio_at is None:
            self.first_audio_at = time.perf_counter()
            await self.session.set_state("speaking")
        await self.session.send_audio(self.turn, seq, pcm)

    async def finish(self) -> None:
        self.items.put_nowait(None)
        await self.runner

    async def cancel(self) -> None:
        for task in self.synth_tasks:
            task.cancel()
        self.runner.cancel()
        await asyncio.gather(*self.synth_tasks, self.runner, return_exceptions=True)


class VoiceSession:
    def __init__(self, ws: WebSocket, http: httpx.AsyncClient, client_ip: str):
        self.ws = ws
        self.sarvam = SarvamClient(http)
        self.id = uuid.uuid4().hex
        self.client_ip = client_ip
        self.history: list[dict[str, Any]] = []
        self.lang_pref = "auto"
        self.language = "en-IN"
        self.voice = "female"
        self.audio_out = True
        self.turn = 0
        self.state = "idle"
        self.state_turn = 0
        self.response_task: asyncio.Task | None = None
        self.heard: dict[int, int | None] = {}
        self.last_final: dict[str, Any] | None = None
        self.last_barge_in_turn = -1
        self.user_turns = 0
        # Caller words not yet answered, oldest first: (turn numbers, text or pending STT task)
        self.carry: list[tuple[list[int], Any]] = []
        self.started_call = False
        self.end_requested = False
        self.closed = False
        self.send_lock = asyncio.Lock()

    # ---------------------------------------------------------------- I/O
    async def send_json(self, obj: dict[str, Any]) -> None:
        if self.closed:
            return
        try:
            async with self.send_lock:
                await self.ws.send_text(json.dumps(obj, ensure_ascii=False))
        except Exception:
            self.closed = True

    async def send_audio(self, turn: int, seq: int, pcm: bytes) -> None:
        if self.closed:
            return
        header = json.dumps({"turn": turn, "seq": seq, "sr": settings.tts_sample_rate}).encode()
        try:
            async with self.send_lock:
                await self.ws.send_bytes(struct.pack(">I", len(header)) + header + pcm)
        except Exception:
            self.closed = True

    async def set_state(self, state: str) -> None:
        # Also re-send an unchanged state when a new turn starts, so the browser always
        # knows which turn the state belongs to (e.g. "thinking" -> "thinking").
        if state != self.state or self.turn != self.state_turn:
            self.state = state
            self.state_turn = self.turn
            await self.send_json({"type": "state", "state": state, "turn": self.turn})

    def tts_language_for(self, text: str) -> str:
        return detect_script_language(text, context_language=self.language)

    # ---------------------------------------------------------------- loop
    async def run(self) -> None:
        deadline = asyncio.create_task(self._deadline())
        try:
            while not self.closed:
                message = await self.ws.receive()
                if message["type"] == "websocket.disconnect":
                    break
                if message.get("bytes") is not None:
                    await self._on_audio(message["bytes"])
                elif message.get("text"):
                    await self._on_message(message["text"])
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            self.closed = True
            deadline.cancel()
            await self._cancel_response()
            for _, item in self.carry:
                if isinstance(item, asyncio.Task) and not item.done():
                    item.cancel()
            log.info("session %s ended after %d customer turns", self.id[:8], self.user_turns)

    async def _deadline(self) -> None:
        await asyncio.sleep(settings.max_session_seconds)
        await self._cancel_response()
        await self._end("time_limit")

    async def _end(self, reason: str) -> None:
        if self.closed:
            return
        await self.send_json({"type": "session_end", "reason": reason})
        self.closed = True
        try:
            await self.ws.close(code=1000)
        except Exception:
            pass

    async def _on_message(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            return
        kind = msg.get("type")
        if kind == "start" and not self.started_call:
            self.started_call = True
            pref = msg.get("language", "auto")
            self.lang_pref = pref if pref in TTS_LANGUAGES else "auto"
            self.language = self.lang_pref if self.lang_pref != "auto" else "en-IN"
            self.voice = "male" if msg.get("voice") == "male" else "female"
            self.audio_out = msg.get("audio_out", True) is not False
            await self.send_json({
                "type": "ready",
                "session": self.id[:8],
                "agent_name": agent.VOICES[self.voice]["name"],
                "language": self.language,
                "max_session_seconds": settings.max_session_seconds,
            })
            await self._start_response(greeting=True)
        elif kind == "text" and self.started_call:
            text = str(msg.get("text", ""))[: settings.max_text_chars].strip()
            if text:
                await self._start_response(text=text)
        elif kind == "barge_in":
            await self._on_barge_in(msg.get("turn"), msg.get("heard_seq"))
        elif kind == "end":
            await self._cancel_response()
            await self._end("caller_ended")
        elif kind == "ping":
            await self.send_json({"type": "pong"})

    async def _on_audio(self, data: bytes) -> None:
        if not self.started_call or self.closed:
            return
        max_bytes = int(settings.max_utterance_seconds * INPUT_SAMPLE_RATE) * 2
        pcm = data[:max_bytes]
        if len(pcm) % 2:
            pcm = pcm[:-1]
        if len(pcm) < INPUT_SAMPLE_RATE * 2 * 0.2:  # under 200 ms: ignore
            return
        await self._start_response(audio=pcm)

    async def _on_barge_in(self, turn: Any, heard_seq: Any) -> None:
        heard = heard_seq if isinstance(heard_seq, int) else None
        if not isinstance(turn, int):
            return
        self.last_barge_in_turn = turn
        if self.response_task and not self.response_task.done() and turn == self.turn:
            self.heard[turn] = heard
            await self._cancel_response()
            await self.set_state("listening")
        elif self.last_final and self.last_final["turn"] == turn and heard is not None:
            # Turn already finished server-side but the caller cut the audio short:
            # keep only what they actually heard.
            spoken = [t for s, t in self.last_final["sent"] if s <= heard]
            if len(spoken) < len(self.last_final["sent"]):
                idx = self.last_final["index"]
                if idx < len(self.history) and self.history[idx]["role"] == "assistant":
                    self.history[idx]["content"] = (" ".join(spoken) + " …") if spoken else "…"

    # ----------------------------------------------------------- responses
    async def _start_response(self, audio: bytes | None = None, text: str | None = None, greeting: bool = False) -> None:
        await self._cancel_response()
        if not greeting and self.user_turns >= settings.max_turns_per_session:
            await self._end("turn_limit")
            return
        self.turn += 1
        # Tell the browser which turn this message became, so barge-ins name the right turn.
        source = "greeting" if greeting else ("audio" if audio is not None else "text")
        await self.send_json({"type": "turn_start", "turn": self.turn, "source": source})
        self.response_task = asyncio.create_task(self._respond(self.turn, audio, text, greeting))

    async def _cancel_response(self) -> None:
        task = self.response_task
        if task and not task.done():
            task.cancel()
            try:
                await task
            except BaseException:
                pass

    def _messages(self) -> list[dict[str, Any]]:
        history = self.history
        if len(history) > 40:
            start = len(history) - 40
            while start < len(history) and history[start]["role"] != "user":
                start += 1
            history = history[start:]
        messages = [{"role": "system", "content": agent.build_system_prompt(self.voice, self.language)}] + history
        # Name the reply language on the latest customer message, in this request's copy only.
        for i in range(len(messages) - 1, 0, -1):
            if messages[i]["role"] == "user":
                note = agent.reply_language_note(self.language)
                messages[i] = {**messages[i], "content": f"{messages[i].get('content') or ''}\n\n{note}"}
                break
        return messages

    async def _resolve_carry(self, turn: int) -> tuple[str, list[int], dict[str, Any] | None]:
        """Join the transcripts of all unanswered utterances, oldest first.

        Awaits are shielded: if this turn is cancelled, a running STT request carries on
        and stays queued for the next turn. A failed STT request is dropped from the
        queue; if it belongs to this turn, the error is raised.
        Returns (joined text, turns whose words it contains, this turn's STT result).
        """
        texts: list[str] = []
        turns: list[int] = []
        current: dict[str, Any] | None = None
        for entry_turns, item in list(self.carry):
            if isinstance(item, str):
                piece = item
            else:
                try:
                    result = await asyncio.shield(item)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    self.carry = [entry for entry in self.carry if entry[1] is not item]
                    if turn in entry_turns:
                        raise
                    continue
                piece = result.get("transcript") or ""
                if turn in entry_turns:
                    current = result
            if re.search(r"\w", piece):
                texts.append(piece.strip())
                turns.extend(entry_turns)
        return " ".join(texts), turns, current

    async def _end_failed_turn(self, turn: int, user_committed: bool) -> None:
        # Every turn ends with turn_end, failures included, so clients never wait for it.
        # If the caller's words were never transcribed, "empty" lets the browser drop the
        # placeholder row it shows for them.
        metrics: dict[str, Any] = {"error": True}
        if not user_committed:
            metrics["empty"] = True
        await self.send_json({"type": "turn_end", "turn": turn, "metrics": metrics})
        await self.set_state("listening")

    async def _respond(self, turn: int, audio: bytes | None, text: str | None, greeting: bool) -> None:
        t0 = time.perf_counter()
        metrics: dict[str, Any] = {}
        speaker = TurnSpeaker(self, turn)
        user_committed = False
        final_committed = False
        step_first_seq = 1
        user_msg: dict[str, Any] | None = None
        merged_turns: list[int] = []
        try:
            if greeting:
                line = agent.greeting(self.language, self.voice)
                self.history.append({"role": "user", "content": "(The customer has joined the call.)"})
                self.history.append({"role": "assistant", "content": line})
                final_committed = True
                for sentence in re.split(r"(?<=[.!?।])\s+", line):
                    speaker.say(sentence, cacheable=True)
                await speaker.finish()
                self.last_final = {"turn": turn, "index": len(self.history) - 1, "sent": list(speaker.sent)}
                await self.send_json({"type": "turn_end", "turn": turn, "metrics": {}})
                await self.set_state("listening")
                return

            # 1. Speech-to-text (or typed text). Words from earlier utterances that were cut
            # off before the caller heard any reply are still queued in self.carry and get
            # answered together with this one ("I want a card ... for travel").
            t_stt = time.perf_counter()
            if audio is not None:
                await self.set_state("thinking")
                hint = self.lang_pref if self.lang_pref != "auto" else "unknown"
                self.carry.append(([turn], asyncio.ensure_future(self.sarvam.transcribe(audio, INPUT_SAMPLE_RATE, hint))))
            else:
                self.carry.append(([turn], text or ""))
            transcript, merged_turns, stt = await self._resolve_carry(turn)
            if audio is not None:
                metrics["stt_ms"] = _ms(t_stt)
            if not transcript:
                self.carry.clear()  # nothing but silence or noise so far
                if self.last_barge_in_turn == turn - 1:
                    speaker.say(agent.localized(agent.SORRY_LINES, self.language, self.voice), cacheable=True)
                    await speaker.finish()
                await self.send_json({"type": "turn_end", "turn": turn, "metrics": {**metrics, "empty": True}})
                await self.set_state("listening")
                return

            # Commit the caller's words; no await between resolving and committing.
            self.carry.clear()
            user_msg = {"role": "user", "content": transcript}
            self.history.append(user_msg)
            user_committed = True
            self.user_turns += 1

            if stt is not None:
                detected = normalize_language(stt.get("language_code"))
                prob = stt.get("language_probability")
                if (
                    self.lang_pref == "auto"
                    and detected
                    and detected != self.language
                    and (prob is None or prob >= 0.6)
                    and len((stt.get("transcript") or "").split()) >= 2
                ):
                    self.language = detected
                shown_lang = detected or self.language
            else:
                if self.lang_pref == "auto" and audio is None:
                    script_lang = detect_script_language(text or "", self.language)
                    # Typed Latin-script text of a few words means English; shorter text
                    # ("ok", "yes") keeps the current language.
                    if script_lang != "en-IN" or len((text or "").split()) >= 3:
                        self.language = script_lang
                shown_lang = self.language
            event: dict[str, Any] = {"type": "transcript", "turn": turn, "text": transcript, "lang": shown_lang}
            if audio is not None:
                event["stt_ms"] = metrics["stt_ms"]
            else:
                event["typed"] = True
            earlier = [t for t in merged_turns if t != turn]
            if earlier:
                event["merged_turns"] = earlier
            await self.send_json(event)

            if settings.log_transcripts:
                log.info("[%s] customer: %s", self.id[:8], transcript)
            await self.set_state("thinking")

            # 2. LLM with tools, streaming sentences into TTS as they complete
            metrics["llm_ms"] = 0
            for step in range(MAX_LLM_STEPS):
                step_first_seq = speaker.seq + 1
                chunker = SentenceChunker()
                text_buf = ""
                tool_calls: list[dict[str, Any]] = []
                t_llm = time.perf_counter()
                async for kind, value in self.sarvam.chat_stream(self._messages(), agent.TOOLS, self.id):
                    if kind == "text":
                        if "llm_first_token_ms" not in metrics:
                            metrics["llm_first_token_ms"] = _ms(t_llm)
                        text_buf += value
                        for sentence in chunker.push(value):
                            speaker.say(sentence)
                    else:
                        tool_calls = value["tool_calls"]
                tail = chunker.flush()
                if tail:
                    speaker.say(tail)
                metrics["llm_ms"] += _ms(t_llm)

                if tool_calls and step < MAX_LLM_STEPS - 1:
                    outcomes = [agent.execute_tool(tc["name"], tc["arguments"], self.id, self.language) for tc in tool_calls]
                    # Commit the call and its results together (no await in between).
                    self.history.append({
                        "role": "assistant",
                        "content": text_buf,
                        "tool_calls": [
                            {"id": tc["id"], "type": "function", "function": {"name": tc["name"], "arguments": tc["arguments"]}}
                            for tc in tool_calls
                        ],
                    })
                    for tc, outcome in zip(tool_calls, outcomes):
                        self.history.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps(outcome.result, ensure_ascii=False)})
                    for tc, outcome in zip(tool_calls, outcomes):
                        metrics.setdefault("tools", []).append(tc["name"])
                        if outcome.ui_event:
                            await self.send_json({**outcome.ui_event, "turn": turn})
                        if outcome.end_call:
                            self.end_requested = True
                    if all(o.end_call for o in outcomes):
                        if not text_buf.strip():
                            # The model ended the call without a word: never hang up silently.
                            goodbye = agent.localized(agent.GOODBYE_LINES, self.language, self.voice)
                            speaker.say(goodbye, cacheable=True)
                            self.history.append({"role": "assistant", "content": goodbye})
                        final_committed = True
                        break
                    continue

                content = text_buf.strip()
                if not content:
                    content = agent.localized(agent.SORRY_LINES, self.language, self.voice)
                    speaker.say(content)
                self.history.append({"role": "assistant", "content": content})
                final_committed = True
                break
            else:
                final_committed = True

            await speaker.finish()
            self.last_final = {
                "turn": turn,
                "index": len(self.history) - 1,
                "sent": [(s, t) for s, t in speaker.sent if s >= step_first_seq],
            }
            if speaker.first_text_at is not None:
                # Caller's words in -> first reply sentence ready (speech-to-text, LLM, any tools)
                metrics["first_sentence_ms"] = int((speaker.first_text_at - t0) * 1000)
            if speaker.first_audio_at is not None:
                metrics["voice_to_voice_ms"] = int((speaker.first_audio_at - t0) * 1000)
            metrics["total_ms"] = _ms(t0)
            metrics["lang"] = self.language
            if speaker.tts_errors:
                metrics["tts_errors"] = speaker.tts_errors
            log.info("session %s turn %d metrics %s", self.id[:8], turn, json.dumps(metrics))
            await self.send_json({"type": "turn_end", "turn": turn, "metrics": metrics})
            if self.end_requested:
                await asyncio.sleep(0.2)
                await self._end("goodbye")
                return
            await self.set_state("listening")
        except asyncio.CancelledError:
            raise
        except SarvamError as exc:
            log.warning("session %s turn %d Sarvam error %s: %s", self.id[:8], turn, exc.status, exc)
            if exc.status == 402:
                message = "This demo has used up its API credits. Please try again later."
            elif exc.status == 429:
                message = "The demo is getting a lot of traffic right now. Please try again in a minute."
            else:
                message = "Something went wrong on our side. Please try again."
            await self.send_json({"type": "error", "message": message})
            if exc.status not in (402, 403):
                speaker.say(agent.localized(agent.TROUBLE_LINES, self.language, self.voice), cacheable=True)
                await speaker.finish()
            await self._end_failed_turn(turn, user_committed)
        except Exception:
            log.exception("session %s turn %d failed", self.id[:8], turn)
            await self.send_json({"type": "error", "message": "Something went wrong on our side. Please try again."})
            await self._end_failed_turn(turn, user_committed)
        finally:
            if not speaker.runner.done():
                await speaker.cancel()
            if user_committed and not final_committed:
                heard = self.heard.get(turn)
                spoken = [t for s, t in speaker.sent if s >= step_first_seq and (heard is None or s <= heard)]
                if not spoken and self.history and self.history[-1] is user_msg:
                    # The caller heard nothing of the reply (and no tool ran): hand the words
                    # back so they are answered together with what the caller says next.
                    self.history.pop()
                    self.carry.insert(0, (merged_turns, user_msg["content"]))
                else:
                    self.history.append({"role": "assistant", "content": (" ".join(spoken) + " …") if spoken else "…"})
