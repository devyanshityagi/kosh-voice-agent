"""Self-serve pages: the catalogue and FAQ data, the eligibility check and the web application form.

Run from the project root:  python -m unittest discover -s tests -v
No network access and no API key needed.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import leads, main, selfserve  # noqa: E402
from app.config import settings  # noqa: E402

GOOD_APPLICATION = {
    "card_id": "cashback_plus",
    "full_name": "Test User",
    "mobile_number": "98765 43210",
    "city": "Pune",
    "consent_given": True,
}


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)


class SelfServeTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)
        # a fresh per-visitor allowance for every test
        patcher = mock.patch.object(selfserve, "limiter", selfserve.ApplicationLimiter())
        patcher.start()
        self.addCleanup(patcher.stop)

    # ------------------------------------------------------------ read-only data
    def test_catalog_has_every_card_with_rupee_symbols(self):
        data = self.client.get("/api/catalog").json()
        self.assertEqual([c["id"] for c in data["cards"]],
                         ["freedom", "cashback_plus", "voyager", "signature", "reserve", "secure", "business_edge"])
        self.assertEqual(data["bank"]["name"], "Kosh Bank")
        self.assertTrue(data["common"]["late_payment_fee_slabs_inr"])
        self.assertFalse([s for s in strings(data) if "Rs " in s])
        self.assertIn("₹1,500", data["cards"][1]["rewards_summary"])

    def test_faq_is_grouped_by_category(self):
        data = self.client.get("/api/faq").json()
        self.assertEqual(data["count"], sum(len(c["entries"]) for c in data["categories"]))
        self.assertGreaterEqual(data["count"], 40)
        self.assertEqual(data["categories"][0]["name"], "Fees and charges")
        first = data["categories"][0]["entries"][0]
        self.assertEqual(set(first), {"id", "question", "answer", "tags"})
        self.assertFalse([s for s in strings(data) if "Rs " in s])

    def test_faq_answers_read_well_on_the_website(self):
        # The FAQ is shared by the voice agent and the FAQ page, so no answer may assume a phone call.
        answers = [e["answer"] for c in self.client.get("/api/faq").json()["categories"] for e in c["entries"]]
        self.assertFalse([a for a in answers if "this call" in a.lower() or "you are talking to" in a.lower()])
        privacy = next(a for a in answers if "Digital Personal Data Protection" in a)
        self.assertIn("never ask for your OTP", privacy)

    # ------------------------------------------------------------ eligibility
    def test_eligibility_for_every_card(self):
        r = self.client.post("/api/eligibility", json={"employment_type": "salaried", "monthly_income_inr": 80000, "age": 30})
        self.assertEqual(r.status_code, 200)
        status = {x["card_id"]: x["status"] for x in r.json()["results"]}
        self.assertEqual(len(status), 7)
        self.assertEqual(status["voyager"], "likely")
        self.assertEqual(status["reserve"], "unlikely")
        self.assertEqual(status["business_edge"], "unlikely")  # self-employed only
        self.assertIn("Indicative", r.json()["note"])

    def test_eligibility_for_one_card(self):
        r = self.client.post("/api/eligibility", json={"card_id": "voyager", "employment_type": "student"})
        results = r.json()["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "unlikely")

    def test_eligibility_rejects_bad_input(self):
        r = self.client.post("/api/eligibility", json={"employment_type": "astronaut", "age": 5, "credit_score": 1000, "card_id": "nope"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(set(r.json()["errors"]), {"employment_type", "age", "credit_score", "card_id"})
        blank = self.client.post("/api/eligibility", json={"employment_type": "salaried", "age": "", "monthly_income_inr": None})
        self.assertEqual(blank.status_code, 200)

    def test_json_only_and_size_limit(self):
        form = self.client.post("/api/eligibility", data={"employment_type": "salaried"})
        self.assertEqual(form.status_code, 415)
        big = self.client.post("/api/applications", content=json.dumps({"full_name": "x" * 5000}),
                               headers={"content-type": "application/json"})
        self.assertEqual(big.status_code, 413)
        not_object = self.client.post("/api/eligibility", json=["salaried"])
        self.assertEqual(not_object.status_code, 400)

    # ------------------------------------------------------------ applications
    def test_application_is_started_with_a_masked_number(self):
        r = self.client.post("/api/applications", json=GOOD_APPLICATION)
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["status"], "started")
        self.assertTrue(body["reference_id"].startswith("KA-"))
        self.assertEqual(body["lead"]["mobile_number"], "98XXXXXX10")
        self.assertNotIn("next_steps", body)  # the site stops at starting the application
        stored = next(lead for lead in leads.list_leads() if lead["reference_id"] == body["reference_id"])
        self.assertEqual(stored["channel"], "web form")
        self.assertEqual(stored["mobile_number"], "98XXXXXX10")

    def test_application_reports_each_problem(self):
        r = self.client.post("/api/applications", json={
            "card_id": "", "full_name": "A1", "mobile_number": "12345", "city": " ", "consent_given": "yes",
        })
        self.assertEqual(r.status_code, 400)
        self.assertEqual(set(r.json()["errors"]), {"card_id", "full_name", "mobile_number", "city", "consent_given"})

    def test_starting_needs_only_the_basics(self):
        # No income questions and no eligibility gate: anything beyond the four details is ignored, not stored.
        before = len(leads.list_leads())
        r = self.client.post("/api/applications", json={**GOOD_APPLICATION, "card_id": "voyager", "employment_type": "student", "monthly_income_inr": 0})
        body = r.json()
        self.assertEqual(body["status"], "started")
        self.assertEqual(len(leads.list_leads()), before + 1)
        stored = next(lead for lead in leads.list_leads() if lead["reference_id"] == body["reference_id"])
        self.assertEqual(stored["card_id"], "voyager")
        self.assertNotIn("employment_type", stored)
        self.assertNotIn("monthly_income_inr", stored)

    def test_applications_are_rate_limited(self):
        with mock.patch.object(settings, "max_applications_per_ip_per_hour", 2):
            codes = [self.client.post("/api/applications", json=GOOD_APPLICATION).status_code for _ in range(3)]
        self.assertEqual(codes, [200, 200, 429])

    def test_typed_forwarded_headers_do_not_reset_the_limit(self):
        # A caller who types a new X-Forwarded-For on every request is still one caller: the
        # proxy appends the address it saw (here 198.51.100.20) and only that entry counts.
        with mock.patch.multiple(settings, max_applications_per_ip_per_hour=2, client_ip_header="", trusted_proxy_hops=1):
            codes = [self.client.post("/api/applications", json=GOOD_APPLICATION,
                                      headers={"X-Forwarded-For": f"203.0.113.{i}, 198.51.100.20"}).status_code
                     for i in range(3)]
        self.assertEqual(codes, [200, 200, 429])

    # ------------------------------------------------------------ pages
    def test_site_pages(self):
        for path in ("/cards", "/eligibility", "/apply", "/faq", "/cards/voyager"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, path)
            self.assertIn("text/html", r.headers["content-type"])
            self.assertEqual(r.headers.get("cache-control"), "no-cache")
        self.assertEqual(self.client.get("/cards/no-such-card").status_code, 404)

    def test_unknown_addresses_get_the_not_found_page(self):
        for path in ("/nope", "/cards/voyager/extra", "/faq/anything"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 404, path)
            self.assertIn("text/html", r.headers["content-type"], path)
            self.assertEqual(r.headers.get("cache-control"), "no-cache", path)
        # Machine addresses keep a plain JSON 404, and other errors are unchanged.
        for path in ("/api/nope", "/static/nope.js", "/favicon.ico"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 404, path)
            self.assertIn("application/json", r.headers["content-type"], path)
        self.assertEqual(self.client.post("/nope").status_code, 404)
        self.assertIn("application/json", self.client.post("/nope").headers["content-type"])
        self.assertEqual(self.client.post("/cards").status_code, 405)


if __name__ == "__main__":
    unittest.main()
