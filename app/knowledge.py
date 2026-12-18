"""FAQ knowledge base with a small, dependency-free BM25 retriever.

The LLM calls `search_knowledge_base` with an English query (it translates from
Hindi/Tamil/etc. itself), so lexical BM25 over an English FAQ is accurate enough
for a ~60-entry knowledge base and adds no model download or latency.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache

from .catalog import cards, rupees
from .config import DATA_DIR

STOPWORDS = set(
    """a an and are as at be by can do does for from has have how i if in is it its me my of on or our so
    that the their them there these this to was what when where which who why will with you your would could
    should about any get give tell much many please kosh bank card cards credit""".split()
)

SYNONYMS = {
    "fee": ["charge", "fees", "charges"],
    "charge": ["fee", "fees"],
    "forex": ["foreign", "currency", "markup", "international"],
    "foreign": ["forex", "international", "abroad"],
    "abroad": ["international", "foreign", "travel"],
    "cibil": ["credit", "score", "bureau"],
    "score": ["cibil", "bureau"],
    "lounge": ["airport"],
    "emi": ["instalment", "installment", "convert"],
    "upi": ["rupay", "qr"],
    "lost": ["stolen", "block", "replacement"],
    "stolen": ["lost", "block"],
    "close": ["cancel", "closure"],
    "cancel": ["close", "closure"],
    "eligible": ["eligibility", "criteria", "qualify", "income"],
    "eligibility": ["eligible", "criteria", "qualify"],
    "salary": ["income", "salaried"],
    "income": ["salary"],
    "document": ["kyc", "documents", "pan", "aadhaar"],
    "kyc": ["documents", "aadhaar", "pan"],
    "point": ["rewards", "reward", "points"],
    "reward": ["points", "cashback", "miles"],
    "mile": ["miles", "points"],
    "limit": ["credit", "limit"],
    "human": ["ai", "person", "bot"],
    "robot": ["ai", "bot", "human"],
    "interest": ["finance", "apr", "rate"],
    "late": ["overdue", "penalty"],
    "fraud": ["unauthorised", "scam", "liability"],
    "network": ["visa", "mastercard", "rupay"],
    "activate": ["activation"],
    "apply": ["application", "process"],
    "deliver": ["delivery", "dispatch", "receive"],
    "waive": ["waiver", "waived"],
    "hidden": ["transparency", "kfs", "charges"],
    "insurance": ["cover"],
    "student": ["secured", "homemaker", "fixed", "deposit"],
    "fd": ["fixed", "deposit", "secured"],
    "addon": ["add", "family", "supplementary"],
    "family": ["add", "addon", "supplementary"],
}


def _stem(token: str) -> str:
    for suffix in ("ations", "ation", "ings", "ing", "ies", "ied", "es", "ed", "s"):
        if len(token) > len(suffix) + 2 and token.endswith(suffix):
            if suffix in ("ies", "ied"):
                return token[: -len(suffix)] + "y"
            return token[: -len(suffix)]
    return token


def tokenize(text: str) -> list[str]:
    text = text.lower().replace("add-on", "addon").replace("e-kyc", "ekyc").replace("₹", " rs ")
    raw = re.findall(r"[a-z0-9]+", text)
    return [_stem(t) for t in raw if t not in STOPWORDS and len(t) > 1]


@dataclass
class Entry:
    id: str
    question: str
    answer: str
    tags: list[str] = field(default_factory=list)
    category: str = ""

    def text_for_index(self) -> list[str]:
        # Question and tags are weighted twice as heavily as the answer body.
        q = tokenize(self.question)
        t = tokenize(" ".join(self.tags))
        a = tokenize(self.answer)
        return q * 2 + t * 2 + a


def _parse_faq_markdown(text: str) -> list[Entry]:
    entries: list[Entry] = []
    category = ""
    current: dict | None = None
    for line in text.splitlines():
        if line.startswith("# ") and not line.startswith("# Kosh"):
            category = line[2:].strip()
            continue
        if line.startswith("## Q:"):
            if current:
                entries.append(Entry(**current))
            current = {"id": f"faq-{len(entries) + 1}", "question": line[5:].strip(), "answer": "", "tags": [], "category": category}
            continue
        if current is None:
            continue
        if line.startswith("Tags:"):
            current["tags"] = [t.strip() for t in line[5:].split(",") if t.strip()]
        elif line.strip():
            current["answer"] = (current["answer"] + " " + line.strip()).strip()
    if current:
        entries.append(Entry(**current))
    return entries


def _card_entries() -> list[Entry]:
    entries = []
    for c in cards():
        fee = (
            "Lifetime free, no joining or annual fee."
            if c["annual_fee_inr"] == 0
            else f"Joining fee {rupees(c['joining_fee_inr'])} and annual fee {rupees(c['annual_fee_inr'])} plus GST"
            + (f"; annual fee waived on yearly spends of {rupees(c['fee_waiver_annual_spend_inr'])}." if c.get("fee_waiver_annual_spend_inr") else ".")
        )
        body = (
            f"{c['name']} ({c['tier']}): {c['headline']}. {fee} Rewards: {c['rewards_summary']}. "
            f"Benefits: {'; '.join(c['benefits'])}. Forex markup {c['forex_markup_pct']}%. "
            f"Interest {c['interest_rate_monthly_pct']}% per month on unpaid balances, up to {c['interest_free_days']} days interest-free. "
            f"Networks: {', '.join(c['networks'])}. Best for: {c['best_for']}."
        )
        name_words = c["name"].replace("Kosh", "").strip()
        entries.append(
            Entry(
                id=f"card-{c['id']}",
                question=f"What are the features, fees, rewards and benefits of {c['name']}?",
                answer=body,
                tags=[name_words, c["id"].replace("_", " "), c["tier"], "features", "benefits", "details"],
                category="Card details",
            )
        )
    return entries


class BM25Index:
    def __init__(self, entries: list[Entry], k1: float = 1.4, b: float = 0.75):
        self.entries = entries
        self.k1, self.b = k1, b
        self.docs = [Counter(e.text_for_index()) for e in entries]
        self.lengths = [sum(d.values()) for d in self.docs]
        self.avgdl = sum(self.lengths) / max(1, len(self.lengths))
        df: Counter = Counter()
        for d in self.docs:
            df.update(d.keys())
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, k: int = 3) -> list[tuple[float, Entry]]:
        q_tokens = tokenize(query)
        expanded = list(q_tokens)
        for t in q_tokens:
            for syn in SYNONYMS.get(t, []):
                expanded.extend(tokenize(syn))
        q_counts = Counter(expanded)
        scores = []
        for i, doc in enumerate(self.docs):
            s = 0.0
            for t, qf in q_counts.items():
                if t not in doc:
                    continue
                tf = doc[t]
                weight = 1.0 if t in q_tokens else 0.4  # synonyms count less than the user's own words
                denom = tf + self.k1 * (1 - self.b + self.b * self.lengths[i] / self.avgdl)
                s += weight * self.idf.get(t, 0) * tf * (self.k1 + 1) / denom
            if s > 0:
                scores.append((s, self.entries[i]))
        scores.sort(key=lambda x: x[0], reverse=True)
        return scores[:k]


@lru_cache(maxsize=1)
def get_index() -> BM25Index:
    text = (DATA_DIR / "faq.md").read_text(encoding="utf-8")
    entries = _parse_faq_markdown(text) + _card_entries()
    return BM25Index(entries)


MIN_SCORE = 2.0


def search_knowledge_base(query: str, k: int = 3) -> dict:
    query = (query or "").strip()
    if not query:
        return {"results": [], "note": "Empty query."}
    hits = get_index().search(query, k=k)
    results = [
        {"question": e.question, "answer": e.answer.replace("Rs ", "₹"), "relevance": round(score, 2)}
        for score, e in hits
        if score >= MIN_SCORE
    ]
    if not results:
        return {
            "results": [],
            "note": "No matching entry. Do not guess: tell the customer a Kosh Bank specialist will confirm, and offer a callback.",
        }
    return {"results": results}
