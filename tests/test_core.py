"""Offline unit tests: catalog maths, eligibility, FAQ search, text handling, tools.

Run from the project root:  python -m unittest discover -s tests -v
No network access and no API key needed.
"""

from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import agent, catalog, knowledge, leads  # noqa: E402
from app.text_utils import (  # noqa: E402
    SentenceChunker,
    clean_for_tts,
    detect_script_language,
    mask_mobile,
    normalize_language,
    normalize_mobile,
)


def top_id(result: dict) -> str:
    return result["top_recommendations"][0]["card_id"]


class CatalogTests(unittest.TestCase):
    def test_rupees_indian_format(self):
        self.assertEqual(catalog.rupees(499), "₹499")
        self.assertEqual(catalog.rupees(12500), "₹12,500")
        self.assertEqual(catalog.rupees(150000), "₹1.5 lakh")
        self.assertEqual(catalog.rupees(1_00_00_000), "₹1 crore")

    def test_card_lookup_is_forgiving(self):
        self.assertEqual(catalog.card_by_id("voyager")["id"], "voyager")
        self.assertEqual(catalog.card_by_id("Kosh Cashback Plus")["id"], "cashback_plus")
        self.assertEqual(catalog.card_by_id("cashback plus")["id"], "cashback_plus")
        self.assertIsNone(catalog.card_by_id("platinum unicorn"))

    def test_online_shopper_gets_cashback_plus(self):
        r = catalog.recommend_cards(["online_shopping"], monthly_spend_inr=30000, monthly_income_inr=60000, employment_type="salaried")
        self.assertEqual(top_id(r), "cashback_plus")
        self.assertEqual(r["top_recommendations"][0]["annual_fee_payable_inr"], 0)  # 3.6 lakh/yr crosses the waiver

    def test_frequent_traveller_gets_a_travel_card(self):
        r = catalog.recommend_cards(["travel"], monthly_spend_inr=60000, monthly_income_inr=150000,
                                    employment_type="salaried", international_trips_per_year=3)
        self.assertIn(top_id(r), ("voyager", "signature", "reserve"))

    def test_student_is_steered_to_secure(self):
        r = catalog.recommend_cards(["building_credit"], employment_type="student", age=20)
        self.assertEqual(top_id(r), "secure")

    def test_self_employed_business_spender(self):
        r = catalog.recommend_cards(["business"], monthly_spend_inr=40000, employment_type="self_employed")
        self.assertEqual(top_id(r), "business_edge")

    def test_no_fee_preference(self):
        r = catalog.recommend_cards(["upi_everyday"], monthly_spend_inr=10000, prefers_no_annual_fee=True,
                                    monthly_income_inr=30000, employment_type="salaried")
        self.assertEqual(top_id(r), "freedom")

    def test_assumed_spend_is_disclosed(self):
        r = catalog.recommend_cards(["groceries"])
        self.assertTrue(any("assumed" in a for a in r["assumptions"]))

    def test_eligibility_statuses(self):
        self.assertEqual(catalog.check_eligibility("voyager", employment_type="salaried", monthly_income_inr=90000)["status"], "likely")
        low = catalog.check_eligibility("voyager", employment_type="salaried", monthly_income_inr=25000)
        self.assertEqual(low["status"], "unlikely")
        self.assertTrue(low["alternatives_customer_may_qualify_for"])
        self.assertEqual(catalog.check_eligibility("reserve")["status"], "need_more_info")
        self.assertEqual(catalog.check_eligibility("business_edge", employment_type="salaried")["status"], "unlikely")
        self.assertEqual(catalog.check_eligibility("voyager", age=17, employment_type="salaried", monthly_income_inr=90000)["status"], "unlikely")
        self.assertIn("error", catalog.check_eligibility("nope"))

    def test_retired_applicants_have_their_own_age_limit(self):
        pension = {"employment_type": "retired", "monthly_income_inr": 40000}
        self.assertEqual(catalog.check_eligibility("freedom", age=62, **pension)["status"], "likely")
        older = catalog.check_eligibility("freedom", age=72, **pension)
        self.assertEqual(older["status"], "unlikely")
        self.assertIn("maximum age for this profile is 70", older["reasons"])
        # The salaried limit is unchanged, and an unknown way of earning asks rather than refuses.
        self.assertEqual(catalog.check_eligibility("freedom", age=62, employment_type="salaried", monthly_income_inr=40000)["status"], "unlikely")
        self.assertEqual(catalog.check_eligibility("freedom", age=62)["status"], "need_more_info")
        student = catalog.check_eligibility("freedom", age=30, employment_type="student")
        self.assertIn("Kosh Freedom is available to salaried, self-employed and retired customers", student["reasons"])
        # A card that doesn't take retired applicants says only that, not another profile's age limit.
        other = catalog.check_eligibility("voyager", age=62, **pension)
        self.assertEqual(other["status"], "unlikely")
        self.assertEqual(other["reasons"], ["Kosh Voyager is available to salaried and self-employed customers"])
        self.assertIn("up to 65 if self-employed, 70 if retired", catalog.catalog_prompt_summary())

    def test_secure_card_needs_no_income(self):
        r = catalog.check_eligibility("secure", employment_type="student", age=19)
        self.assertNotEqual(r["status"], "unlikely")

    def test_prompt_summary_mentions_every_card(self):
        summary = catalog.catalog_prompt_summary()
        for card in catalog.cards():
            self.assertIn(card["name"], summary)


class KnowledgeTests(unittest.TestCase):
    def assertTopQuestion(self, query: str, fragment: str):
        results = knowledge.search_knowledge_base(query)["results"]
        self.assertTrue(results, f"no results for {query!r}")
        self.assertIn(fragment.lower(), results[0]["question"].lower(), f"query {query!r} -> {results[0]['question']!r}")

    def test_common_questions(self):
        self.assertTopQuestion("late payment charges", "late payment")
        self.assertTopQuestion("does applying hurt my cibil score", "affect my credit score")
        self.assertTopQuestion("lounge access", "lounge")
        self.assertTopQuestion("forex markup on international spends", "foreign currency")
        self.assertTopQuestion("lost my card", "lost or stolen")
        self.assertTopQuestion("is this a bot or a real person", "human or an ai")
        self.assertTopQuestion("documents required", "documents")

    def test_rupee_symbol_in_answers(self):
        results = knowledge.search_knowledge_base("late payment charges")["results"]
        self.assertNotIn("Rs ", results[0]["answer"])

    def test_unknown_question_returns_callback_note(self):
        r = knowledge.search_knowledge_base("weather forecast for tomorrow in Shimla")
        self.assertEqual(r["results"], [])
        self.assertIn("callback", r["note"])


class TextUtilsTests(unittest.TestCase):
    def chunk(self, pieces: list[str]) -> list[str]:
        c = SentenceChunker()
        out: list[str] = []
        for p in pieces:
            out += c.push(p)
        tail = c.flush()
        return out + ([tail] if tail else [])

    def test_sentence_splitting(self):
        self.assertEqual(self.chunk(["Hello there. ", "How can I help", "? Sure."]), ["Hello there.", "How can I help?", "Sure."])

    def test_hindi_danda_and_abbreviations(self):
        self.assertEqual(self.chunk(["यह card बहुत अच्छा है। ", "Fee Rs. 499 है।"]), ["यह card बहुत अच्छा है।", "Fee Rs. 499 है।"])

    def test_decimals_are_not_split(self):
        self.assertEqual(self.chunk(["You get 2.5% back. ", "Nice."]), ["You get 2.5% back.", "Nice."])

    def test_long_sentence_split_at_comma(self):
        long = "This card gives you cashback on groceries, " + "and on online shopping " * 12
        parts = self.chunk([long])
        self.assertGreater(len(parts), 1)

    def test_script_detection(self):
        self.assertEqual(detect_script_language("Kosh Voyager is great"), "en-IN")
        self.assertEqual(detect_script_language("यह कार्ड अच्छा है"), "hi-IN")
        self.assertEqual(detect_script_language("हे कार्ड चांगले आहे", "mr-IN"), "mr-IN")
        self.assertEqual(detect_script_language("இந்த அட்டை"), "ta-IN")
        self.assertEqual(detect_script_language("ఈ కార్డు"), "te-IN")

    def test_language_normalisation(self):
        self.assertEqual(normalize_language("or-IN"), "od-IN")
        self.assertEqual(normalize_language("en-US"), "en-IN")
        self.assertIsNone(normalize_language("ur-IN"))
        self.assertIsNone(normalize_language(None))

    def test_mobile_numbers(self):
        self.assertEqual(normalize_mobile("+91 98765 43210"), "9876543210")
        self.assertEqual(normalize_mobile("09876543210"), "9876543210")
        self.assertIsNone(normalize_mobile("12345"))
        self.assertIsNone(normalize_mobile("5876543210"))
        self.assertEqual(mask_mobile("9876543210"), "98XXXXXX10")

    def test_clean_for_tts(self):
        self.assertEqual(clean_for_tts("**Great** choice 👍 see https://x.y"), "Great choice see")


class AgentToolTests(unittest.TestCase):
    def run_tool(self, name: str, args: dict) -> agent.ToolOutcome:
        return agent.execute_tool(name, json.dumps(args), "test-session", "en-IN")

    def test_tool_schemas_are_valid_json(self):
        names = [t["function"]["name"] for t in agent.TOOLS]
        self.assertEqual(sorted(names), sorted(["recommend_cards", "check_eligibility", "search_knowledge_base",
                                                "start_application", "schedule_callback", "end_call"]))
        json.dumps(agent.TOOLS)

    def test_number_parsing(self):
        self.assertEqual(agent._num("₹1,50,000"), 150000)
        self.assertEqual(agent._num("1.5 lakh"), 150000)
        self.assertEqual(agent._num("2 lakhs"), 200000)
        self.assertEqual(agent._num("50k"), 50000)
        self.assertEqual(agent._num(42), 42)
        self.assertIsNone(agent._num(True))
        self.assertIsNone(agent._num("nothing"))
        self.assertIsNone(agent._num(float("nan")))

    def test_bad_json_arguments(self):
        out = agent.execute_tool("recommend_cards", "{not json", "s", "en-IN")
        self.assertIn("error", out.result)

    def test_recommend_tool_emits_ui_event(self):
        out = self.run_tool("recommend_cards", {"primary_spend_categories": "online_shopping", "monthly_spend_inr": "30000"})
        self.assertEqual(out.ui_event["type"], "tool")
        self.assertTrue(out.result["top_recommendations"])

    def test_tool_events_carry_what_the_page_draws(self):
        # The web page builds the card match, eligibility badge and FAQ row from these fields.
        rec = self.run_tool("recommend_cards", {"primary_spend_categories": "online_shopping", "monthly_spend_inr": "30000"})
        best = rec.ui_event["data"]["top"][0]
        for key in ("card_id", "card", "net_value_inr", "rewards_inr", "perks_inr", "fee_inr", "eligibility", "why"):
            self.assertIn(key, best)
        self.assertEqual(best["card_id"], top_id(rec.result))
        self.assertLessEqual(len(best["why"]), 3)
        self.assertTrue(rec.ui_event["data"]["assumptions"])

        elig = self.run_tool("check_eligibility", {"card_id": "freedom", "employment_type": "student", "monthly_income_inr": 0})
        data = elig.ui_event["data"]
        self.assertEqual(data["card_id"], "freedom")
        self.assertIn(data["status"], {"likely", "borderline", "need_more_info", "unlikely"})
        self.assertIsInstance(data["missing_info"], list)

        faq = self.run_tool("search_knowledge_base", {"query": "Will applying affect my CIBIL score?"})
        self.assertGreater(faq.ui_event["data"]["hits"], 0)
        self.assertTrue(faq.ui_event["data"]["top_question"])

    def test_card_list_api_has_fields_for_the_catalogue(self):
        import asyncio

        from app import main

        cards = asyncio.run(main.list_cards())
        self.assertEqual(len(cards), len(catalog.cards()))
        for card in cards:
            for key in ("id", "name", "tier", "headline", "fee", "best_for", "network", "reward_type", "lounges_per_year"):
                self.assertIn(key, card)
            self.assertTrue(card["network"])

    def test_application_needs_consent_and_valid_mobile(self):
        out = self.run_tool("start_application", {"full_name": "Test User", "mobile_number": "12345", "city": "Pune",
                                                  "card_id": "cashback_plus", "consent_given": False})
        self.assertEqual(out.result["status"], "not_submitted")
        self.assertEqual(len(out.result["problems"]), 2)
        self.assertIsNone(out.ui_event)

    def test_application_refused_when_clearly_ineligible(self):
        out = self.run_tool("start_application", {"full_name": "Test User", "mobile_number": "9876543210", "city": "Pune",
                                                  "card_id": "reserve", "employment_type": "salaried",
                                                  "monthly_income_inr": 40000, "consent_given": True})
        self.assertEqual(out.result["status"], "not_submitted")
        self.assertTrue(out.result["suggest_instead"])

    def test_application_submitted_and_masked(self):
        out = self.run_tool("start_application", {"full_name": "Test User", "mobile_number": "98765 43210", "city": "Pune",
                                                  "card_id": "cashback_plus", "employment_type": "salaried",
                                                  "monthly_income_inr": 60000, "consent_given": True})
        self.assertEqual(out.result["status"], "submitted")
        self.assertTrue(out.result["reference_id"].startswith("KA-"))
        ref = out.result["reference_id"]
        self.assertEqual(out.result["reference_spoken"], "K, A, dash, " + ", ".join(ref[3:]))
        lead = out.ui_event["lead"]
        self.assertEqual(lead["mobile_number"], "98XXXXXX10")
        self.assertNotIn("session_id", lead)
        self.assertTrue(any(item["reference_id"] == out.result["reference_id"] for item in leads.list_leads()))

    def test_callback_slot_rules(self):
        tomorrow = (datetime.now(agent.IST) + timedelta(days=1)).strftime("%Y-%m-%d")
        base = {"full_name": "Test User", "mobile_number": "9876543210", "consent_given": True, "preferred_date": tomorrow}
        late = self.run_tool("schedule_callback", {**base, "preferred_time": "21:30"})
        self.assertEqual(late.result["status"], "not_scheduled")
        ok = self.run_tool("schedule_callback", {**base, "preferred_time": "11:00"})
        self.assertEqual(ok.result["status"], "scheduled")
        self.assertTrue(ok.result["reference_id"].startswith("KC-"))
        far = (datetime.now(agent.IST) + timedelta(days=30)).strftime("%Y-%m-%d")
        self.assertEqual(self.run_tool("schedule_callback", {**base, "preferred_date": far, "preferred_time": "11:00"}).result["status"], "not_scheduled")

    def test_end_call(self):
        self.assertTrue(self.run_tool("end_call", {}).end_call)

    def test_prompts_greetings_and_voices_for_every_language(self):
        from app.text_utils import TTS_LANGUAGES

        for voice in ("female", "male"):
            for lang in TTS_LANGUAGES:
                prompt = agent.build_system_prompt(voice, lang)
                self.assertIn("Kosh", prompt)
                self.assertTrue(agent.greeting(lang, voice).strip())
                model, speaker = agent.voice_for(voice, lang)
                self.assertIn(model, ("bulbul:v4-flash", "bulbul:v3"))
                self.assertTrue(speaker)


if __name__ == "__main__":
    unittest.main()
