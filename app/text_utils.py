"""Text helpers: streaming sentence chunking, script-based language detection,
TTS clean-up and Indian mobile number handling."""

from __future__ import annotations

import re

# --------------------------------------------------------------- languages
TTS_LANGUAGES = ["en-IN", "hi-IN", "bn-IN", "ta-IN", "te-IN", "kn-IN", "ml-IN", "mr-IN", "gu-IN", "pa-IN", "od-IN"]

LANGUAGE_NAMES = {
    "en-IN": "English",
    "hi-IN": "Hindi",
    "bn-IN": "Bengali",
    "ta-IN": "Tamil",
    "te-IN": "Telugu",
    "kn-IN": "Kannada",
    "ml-IN": "Malayalam",
    "mr-IN": "Marathi",
    "gu-IN": "Gujarati",
    "pa-IN": "Punjabi",
    "od-IN": "Odia",
}

# Unicode block ranges for Indic scripts -> language used for TTS.
_SCRIPT_RANGES = [
    (0x0900, 0x097F, "hi-IN"),  # Devanagari (Hindi; Marathi resolved via context)
    (0x0980, 0x09FF, "bn-IN"),  # Bengali
    (0x0A00, 0x0A7F, "pa-IN"),  # Gurmukhi
    (0x0A80, 0x0AFF, "gu-IN"),  # Gujarati
    (0x0B00, 0x0B7F, "od-IN"),  # Odia
    (0x0B80, 0x0BFF, "ta-IN"),  # Tamil
    (0x0C00, 0x0C7F, "te-IN"),  # Telugu
    (0x0C80, 0x0CFF, "kn-IN"),  # Kannada
    (0x0D00, 0x0D7F, "ml-IN"),  # Malayalam
]


def normalize_language(code: str | None) -> str | None:
    """Map STT language codes onto the 11 languages TTS supports (None if unsupported)."""
    if not code:
        return None
    code = code.strip()
    if code == "or-IN":
        code = "od-IN"
    if code.startswith("en"):
        return "en-IN"
    return code if code in TTS_LANGUAGES else None


def detect_script_language(text: str, context_language: str | None = None) -> str:
    """Pick the TTS language for a sentence from the script it is written in."""
    counts: dict[str, int] = {}
    latin = 0
    for ch in text:
        cp = ord(ch)
        if ("a" <= ch.lower() <= "z"):
            latin += 1
            continue
        for lo, hi, lang in _SCRIPT_RANGES:
            if lo <= cp <= hi:
                counts[lang] = counts.get(lang, 0) + 1
                break
    if counts:
        lang, n = max(counts.items(), key=lambda kv: kv[1])
        if n >= 2:
            if lang == "hi-IN" and context_language == "mr-IN":
                return "mr-IN"
            return lang
    return "en-IN" if latin else (context_language or "en-IN")


# --------------------------------------------------------- sentence chunking
_ABBREVIATIONS = ("p.a.", "rs.", "e.g.", "i.e.", "etc.", "mr.", "mrs.", "ms.", "dr.", "no.", "approx.", "vs.", "st.", "a.m.", "p.m.")
_SENTENCE_END = re.compile(r"[.!?।॥]+[\"')\]]*(?=\s)|\n+")


class SentenceChunker:
    """Accumulates streamed LLM tokens and releases complete sentences for TTS.

    Splitting on sentence boundaries (not mid-sentence) keeps Bulbul's intonation
    natural; a very long sentence is split at its last comma to bound latency.
    """

    def __init__(self, max_chars: int = 220):
        self.buffer = ""
        self.max_chars = max_chars

    def push(self, delta: str) -> list[str]:
        self.buffer += delta
        out: list[str] = []
        while True:
            cut = self._find_cut()
            if cut is None:
                break
            sentence, self.buffer = self.buffer[:cut].strip(), self.buffer[cut:].lstrip()
            if sentence:
                out.append(sentence)
        return out

    def flush(self) -> str | None:
        rest, self.buffer = self.buffer.strip(), ""
        return rest or None

    def _find_cut(self) -> int | None:
        for m in _SENTENCE_END.finditer(self.buffer):
            end = m.end()
            before = self.buffer[:end].rstrip().lower()
            if any(before.endswith(a) for a in _ABBREVIATIONS):
                continue
            # avoid cutting "1." in lists or decimals followed by a space and a digit
            if re.search(r"\b\d\.$", before) and re.match(r"\s*\d", self.buffer[end:end + 3] or ""):
                continue
            return end
        if len(self.buffer) > self.max_chars:
            comma = max(self.buffer.rfind(", ", 0, self.max_chars), self.buffer.rfind("، ", 0, self.max_chars))
            if comma > 40:
                return comma + 1
        return None


# --------------------------------------------------------------- TTS clean-up
_EMOJI = re.compile("[\U0001F300-\U0001FAFF\U00002700-\U000027BF\U0001F000-\U0001F2FF☀-⛿]")
_URL = re.compile(r"https?://\S+|www\.\S+")


def clean_for_tts(text: str) -> str:
    text = _URL.sub("", text)
    text = _EMOJI.sub("", text)
    text = re.sub(r"[*_#`>|~]+", " ", text)  # markdown leftovers
    text = re.sub(r"^\s*[-•]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\bRs\.?\s*(?=\d)", "₹", text)
    text = re.sub(r"\bINR\s*(?=\d)", "₹", text)
    text = text.replace("&", " and ")
    return re.sub(r"\s+", " ", text).strip()


# -------------------------------------------------------------- mobile numbers
def normalize_mobile(raw: str | None) -> str | None:
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10 and digits[0] in "6789":
        return digits
    return None


def mask_mobile(mobile: str | None) -> str:
    if not mobile or len(mobile) < 4:
        return "-"
    return mobile[:2] + "X" * (len(mobile) - 4) + mobile[-2:]
