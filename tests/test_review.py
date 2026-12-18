"""Review mode: cleaning notes, the readable notes file, and the local-only save endpoint.

Run from the project root:  python -m unittest discover -s tests -v
No network access and no API key needed. Notes are written to a temporary folder.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import main, review  # noqa: E402

LOCAL = "http://127.0.0.1:7860"


class CleanNoteTests(unittest.TestCase):
    def test_keeps_known_fields_within_limits(self):
        note = review.clean_note({
            "text": "  Make the call button bigger  ",
            "n": 3,
            "page": "/",
            "selector": "#callBtn",
            "label": "L" * 500,
            "snippet": "Start\n  call",
            "fx": 1.7,
            "fy": -0.2,
            "details": False,
            "unexpected": "dropped",
        })
        self.assertEqual(note["text"], "Make the call button bigger")
        self.assertEqual(note["n"], 3)
        self.assertEqual(len(note["label"]), 300)
        self.assertEqual(note["snippet"], "Start call")
        self.assertEqual((note["fx"], note["fy"]), (1.0, 0.0))
        self.assertIs(note["details"], False)
        self.assertNotIn("unexpected", note)

    def test_keeps_line_breaks_in_the_note_only(self):
        note = review.clean_note({"text": "First line\nSecond line", "label": "Top bar\n## not a heading"})
        self.assertEqual(note["text"], "First line\nSecond line")
        self.assertEqual(note["label"], "Top bar ## not a heading")

    def test_drops_bad_input(self):
        self.assertIsNone(review.clean_note("text"))
        self.assertIsNone(review.clean_note({"text": "   "}))
        self.assertIsNone(review.clean_note({"label": "no text"}))
        for bad_n in (True, 0, -1, "3", 100_000, 2.5):
            self.assertNotIn("n", review.clean_note({"text": "ok", "n": bad_n}), bad_n)


class MarkdownTests(unittest.TestCase):
    NOTES = [
        {"n": 2, "page": "/architecture", "text": "Diagram labels are too small", "label": "Diagram"},
        {
            "n": 1, "page": "/", "text": "Make the call button bigger\nand brighter",
            "label": "Call panel › “Start call”", "snippet": "Start call", "selector": "#callBtn",
            "viewport": "390×844", "scheme": "dark", "phase": "live", "state": "speaking", "tab": "conversation",
        },
        {"n": 3, "page": "/", "text": "## this is not a heading", "label": "Top bar", "phase": "idle", "details": False},
    ]

    def test_groups_notes_by_page_in_number_order(self):
        md = review.to_markdown(self.NOTES, datetime(2026, 12, 17, 15, 30, tzinfo=review.IST))
        self.assertIn("Saved 17 Dec 2026, 15:30 IST · 3 notes", md)
        self.assertLess(md.index("## Demo page (`/`)"), md.index("## Architecture note (`/architecture`)"))
        self.assertLess(md.index("### 1. Call panel › “Start call”"), md.index("### 3. Top bar"))
        self.assertLess(md.index("### 3. Top bar"), md.index("### 2. Diagram"))

    def test_quotes_the_note_and_says_where_it_was_left(self):
        md = review.to_markdown(self.NOTES, datetime(2026, 12, 17, 15, 30, tzinfo=review.IST))
        self.assertIn("> Make the call button bigger\n> and brighter", md)
        self.assertIn("> ## this is not a heading", md)
        self.assertNotIn("\n## this is not a heading", md)
        self.assertIn("- Seen at: 390×844, dark mode, during a call (speaking), conversation tab", md)
        self.assertIn("- Seen at: no call in progress, pipeline details hidden", md)
        self.assertIn("- Element text: “Start call”", md)
        self.assertIn("- Selector: `#callBtn`", md)

    def test_names_the_self_serve_pages(self):
        notes = [
            {"n": 1, "page": "/cards/voyager", "text": "Show the lounge count higher up"},
            {"n": 2, "page": "/faq", "text": "Search should find GST"},
            {"n": 3, "page": "/somewhere", "text": "Unknown page"},
        ]
        md = review.to_markdown(notes, datetime(2026, 12, 17, 15, 30, tzinfo=review.IST))
        self.assertIn("## Card page (voyager) (`/cards/voyager`)", md)
        self.assertIn("## FAQ page (`/faq`)", md)
        self.assertIn("## /somewhere (`/somewhere`)", md)
        self.assertEqual(review.page_name("/apply"), "Apply page")

    def test_empty_list(self):
        md = review.to_markdown([], datetime(2026, 12, 17, 9, 5, tzinfo=review.IST))
        self.assertIn("0 notes", md)
        self.assertIn("No notes.", md)

    def test_write_replaces_both_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "review"
            review.write_notes([review.clean_note({"text": "First", "n": 1, "page": "/"})], folder)
            review.write_notes([], folder)
            saved = json.loads((folder / "notes.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["notes"], [])
            self.assertIn("No notes.", (folder / "notes.md").read_text(encoding="utf-8"))
            self.assertEqual(sorted(p.name for p in folder.iterdir()), ["notes.json", "notes.md"])


class EndpointTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "review"
        patcher = mock.patch.object(review, "REVIEW_DIR", self.folder)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(main.app, base_url=LOCAL)

    def review_on(self, on=True):
        patcher = mock.patch.object(main.settings, "review_notes", on)
        patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, payload, client=None, **headers):
        headers = {"origin": LOCAL, **headers}
        return (client or self.client).post("/api/review-notes", json=payload, headers=headers)

    def test_off_unless_switched_on(self):
        self.review_on(False)
        self.assertEqual(self.client.get("/api/review-notes").status_code, 404)
        self.assertEqual(self.post({"notes": [{"text": "hello"}]}).status_code, 404)
        self.assertFalse(self.folder.exists())

    def test_saves_notes_when_on(self):
        self.review_on()
        self.assertEqual(self.client.get("/api/review-notes").json()["enabled"], True)
        res = self.post({"notes": [{"text": "Bigger button", "n": 1, "page": "/"}, {"text": "   "}]})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["saved"], 1)
        self.assertIn("> Bigger button", (self.folder / "notes.md").read_text(encoding="utf-8"))

    def test_refuses_other_sites_and_bad_requests(self):
        self.review_on()
        rebound = TestClient(main.app, base_url="http://attacker.example:7860")
        cases = {
            "other site": (self.post({"notes": []}, origin="http://attacker.example"), 403),
            "no origin": (self.client.post("/api/review-notes", json={"notes": []}), 403),
            "non-local host": (self.post({"notes": []}, client=rebound, origin="http://attacker.example:7860"), 403),
            "plain text": (self.client.post("/api/review-notes", content="notes", headers={"origin": LOCAL, "content-type": "text/plain"}), 415),
            "not a list": (self.post({"notes": "hello"}), 400),
            "too many": (self.post({"notes": [{"text": "x"}] * (review.MAX_NOTES + 1)}), 400),
            "bad json": (self.client.post("/api/review-notes", content="{", headers={"origin": LOCAL, "content-type": "application/json"}), 400),
        }
        for name, (res, status) in cases.items():
            self.assertEqual(res.status_code, status, name)
        self.assertFalse(self.folder.exists())

    def test_localhost_and_ipv6_loopback_are_local(self):
        self.review_on()
        for base in ("http://localhost:7860", "http://[::1]:7860"):
            client = TestClient(main.app, base_url=base)
            self.assertEqual(self.post({"notes": []}, client=client, origin=base).status_code, 200, base)


if __name__ == "__main__":
    unittest.main()
