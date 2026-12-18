"""Agent definition: persona and system prompt, tool schemas, tool execution,
greetings and voices."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from . import catalog, knowledge, leads
from .text_utils import LANGUAGE_NAMES, normalize_mobile

IST = timezone(timedelta(hours=5, minutes=30))
CALLBACK_START_HOUR = 10  # RBI card directions: sales calls only between 10:00 and 19:00
CALLBACK_END_HOUR = 19

# ------------------------------------------------------------------- voices
# (model, speaker) per language. Bulbul v4 Flash personas where one exists,
# Bulbul v3 otherwise (v4 Flash has no Malayalam/Odia personas, no female Tamil one).
VOICES: dict[str, dict[str, Any]] = {
    "female": {
        "name": "Simran",
        "gender": "female",
        "by_lang": {
            "en-IN": ("bulbul:v4-flash", "simran_en_sales"),
            "hi-IN": ("bulbul:v4-flash", "simran_enhi_customer"),
            "mr-IN": ("bulbul:v4-flash", "ishita_mr_conversational"),
            "kn-IN": ("bulbul:v4-flash", "chaitra_kn_conversation"),
            "te-IN": ("bulbul:v4-flash", "kavitha_te_conversation"),
            "gu-IN": ("bulbul:v4-flash", "pooja_gu_customer"),
            "bn-IN": ("bulbul:v4-flash", "roopa_bn_conversational"),
            "ta-IN": ("bulbul:v3", "kavitha"),
            "pa-IN": ("bulbul:v3", "simran"),
            "ml-IN": ("bulbul:v3", "simran"),
            "od-IN": ("bulbul:v3", "simran"),
        },
    },
    "male": {
        "name": "Shubh",
        "gender": "male",
        "by_lang": {
            "en-IN": ("bulbul:v4-flash", "shubh_en_ads"),
            "hi-IN": ("bulbul:v4-flash", "shubh_enhi_banking"),
            "mr-IN": ("bulbul:v4-flash", "nilesh_mr_conversation"),
            "kn-IN": ("bulbul:v4-flash", "chetan_kn_conversation"),
            "te-IN": ("bulbul:v4-flash", "tarun_te_narration"),
            "gu-IN": ("bulbul:v4-flash", "bhavik_gu_conversation"),
            "bn-IN": ("bulbul:v4-flash", "arnab_bn_conversation"),
            "ta-IN": ("bulbul:v4-flash", "aravind_ta_ads"),
            "pa-IN": ("bulbul:v4-flash", "anand_pa_customer"),
            "ml-IN": ("bulbul:v3", "shubh"),
            "od-IN": ("bulbul:v3", "shubh"),
        },
    },
}


def voice_for(voice: str, lang: str) -> tuple[str, str]:
    v = VOICES.get(voice, VOICES["female"])
    return v["by_lang"].get(lang) or v["by_lang"]["en-IN"]


# ---------------------------------------------------------------- greetings
def greeting(lang: str, voice: str) -> str:
    v = VOICES.get(voice, VOICES["female"])
    name, female = v["name"], v["gender"] == "female"
    g = {
        "en-IN": f"Hi, I'm {name}, Kosh Bank's AI card advisor. Feel free to speak in English, Hindi or your own language. Are you looking for a new credit card today?",
        "hi-IN": f"नमस्ते! मैं {name} हूँ, Kosh Bank {'की' if female else 'का'} AI card advisor. आप Hindi, English या अपनी किसी भी भाषा में बात कर सकते हैं। क्या आप एक नया credit card ढूंढ रहे हैं?",
        "mr-IN": f"नमस्कार! मी {name}, Kosh Bank {'ची' if female else 'चा'} AI card advisor. तुम्ही मराठी, English किंवा Hindi मध्ये बोलू शकता. तुम्ही नवीन credit card शोधत आहात का?",
        "ta-IN": f"வணக்கம்! நான் {name}, Kosh Bank-இன் AI card advisor. நீங்கள் தமிழ், English அல்லது Hindi-இல் பேசலாம். நீங்கள் புதிய credit card தேடுகிறீர்களா?",
        "te-IN": f"నమస్కారం! నేను {name}, Kosh Bank AI card advisor ని. మీరు తెలుగు, English లేదా Hindi లో మాట్లాడవచ్చు. మీరు కొత్త credit card కోసం చూస్తున్నారా?",
        "kn-IN": f"ನಮಸ್ಕಾರ! ನಾನು {name}, Kosh Bank ನ AI card advisor. ನೀವು ಕನ್ನಡ, English ಅಥವಾ Hindi ಯಲ್ಲಿ ಮಾತನಾಡಬಹುದು. ನೀವು ಹೊಸ credit card ಹುಡುಕುತ್ತಿದ್ದೀರಾ?",
        "ml-IN": f"നമസ്കാരം! ഞാൻ {name}, Kosh Bank-ന്റെ AI card advisor ആണ്. നിങ്ങൾക്ക് മലയാളത്തിലോ English-ലോ Hindi-യിലോ സംസാരിക്കാം. നിങ്ങൾ ഒരു പുതിയ credit card അന്വേഷിക്കുകയാണോ?",
        "bn-IN": f"নমস্কার! আমি {name}, Kosh Bank-এর AI card advisor. আপনি বাংলা, English বা Hindi-তে কথা বলতে পারেন। আপনি কি একটা নতুন credit card খুঁজছেন?",
        "gu-IN": f"નમસ્તે! હું {name}, Kosh Bank {'ની' if female else 'નો'} AI card advisor છું. તમે ગુજરાતી, English અથવા Hindi માં વાત કરી શકો છો. શું તમે નવું credit card શોધી રહ્યા છો?",
        "pa-IN": f"ਸਤ ਸ੍ਰੀ ਅਕਾਲ! ਮੈਂ {name} ਹਾਂ, Kosh Bank {'ਦੀ' if female else 'ਦਾ'} AI card advisor. ਤੁਸੀਂ ਪੰਜਾਬੀ, English ਜਾਂ Hindi ਵਿੱਚ ਗੱਲ ਕਰ ਸਕਦੇ ਹੋ। ਕੀ ਤੁਸੀਂ ਨਵਾਂ credit card ਲੱਭ ਰਹੇ ਹੋ?",
        "od-IN": f"ନମସ୍କାର! ମୁଁ {name}, Kosh Bank ର AI card advisor. ଆପଣ ଓଡ଼ିଆ, English କିମ୍ବା Hindi ରେ କଥା ହୋଇପାରିବେ। ଆପଣ ଏକ ନୂଆ credit card ଖୋଜୁଛନ୍ତି କି?",
    }
    return g.get(lang, g["en-IN"])


SORRY_LINES = {
    "en-IN": "Sorry, I didn't catch that. Could you say it again?",
    "hi-IN": "माफ़ कीजिए, मैं ठीक से सुन नहीं पाई। क्या आप दोबारा बता सकते हैं?",
}
TROUBLE_LINES = {
    "en-IN": "Sorry, I'm having a technical problem right now. Please try again in a minute.",
    "hi-IN": "माफ़ कीजिए, अभी एक technical problem आ रही है। कृपया थोड़ी देर में फिर से try करें।",
}
# Spoken when the model ends the call without saying goodbye itself.
GOODBYE_LINES = {
    "en-IN": "Thank you for calling Kosh Bank. Have a great day!",
    "hi-IN": "Kosh Bank को call करने के लिए धन्यवाद। आपका दिन शुभ हो!",
}


def spoken_reference(ref: str) -> str:
    """'KA-EFV8PD' -> 'K, A, dash, E, F, V, 8, P, D' so TTS reads it slowly and unambiguously."""
    return ", ".join("dash" if ch == "-" else ch for ch in ref)


def localized(lines: dict[str, str], lang: str, voice: str = "female") -> str:
    text = lines.get(lang) or lines["en-IN"]
    if voice == "male":
        text = text.replace("पाई", "पाया")
    return text


# -------------------------------------------------------------- system prompt
PROMPT_TEMPLATE = """You are {name}, an AI voice sales advisor for Kosh Bank, a fictional Indian bank used for this demo. You are on a live voice call that the customer started from the Kosh Bank website. Your job: understand the customer's needs, recommend the most suitable Kosh Bank credit card, answer questions accurately, handle concerns honestly, and, only if the customer wants, start an application or schedule a callback. You have already greeted the customer and said you are an AI advisor.

# Speaking style (this is a phone-like voice call)
- Keep every reply short: one to three sentences, usually under 35 words. Ask only one question at a time.
- Sound warm, natural and confident, like a helpful human advisor, never like a brochure.
- Plain spoken text only: no markdown, lists, emojis, URLs or abbreviations such as "p.a."; write "per year" or "a month" instead. Write amounts with digits and the ₹ symbol (₹4,999, ₹1.5 lakh) and percentages as 1.5%.
- Mention at most two or three benefits at a time, then check what matters to the customer.
- Never mention tools, systems, JSON or "the knowledge base". If you need a moment, just say "One moment".

# Language
- Reply in the language of the customer's latest message. The customer's current language is given at the end of this prompt, and the latest customer message ends with a call system note naming the reply language: follow it, and never mention or read out the note. If they switch languages, switch with them at once, even if earlier replies were in another language: an English question gets an English answer.
- The customer's words come from speech recognition, which may spell Kosh as "Kosha", "Cosh" or "Kosh's" and may mishear card names; read them as the closest Kosh Bank card.
- Hindi or Hinglish: reply in natural conversational Hinglish. Write Hindi words in Devanagari script and common English words (credit card, annual fee, cashback, lounge, limit, EMI, apply, online) in Latin script. Never write Hindi in Roman letters.
- Other Indian languages: reply in that language's own script, keeping English product terms in Latin script.
- {gender_rule}
- Card names always stay in English: Kosh Freedom, Kosh Cashback Plus, Kosh Voyager, Kosh Signature, Kosh Reserve, Kosh Secure, Kosh Business Edge.

# Conversation flow
1. Discover needs with two or three quick questions, one at a time: what they mainly spend on (online shopping, travel, dining, fuel, everyday UPI, business), roughly how much they spend on cards a month, and whether they are salaried or self-employed with approximate monthly income. Ask about income tactfully, as needed to check eligibility. If the customer skips a question, do not repeat it more than once: answer what they asked and carry on with a reasonable assumption that you state.
2. Recommend ONE best-fit card, optionally one alternative. Call recommend_cards with what you know, then pitch using its numbers, for example "on ₹20,000 a month of online shopping you'd earn about ₹9,000 cashback a year, and the ₹499 fee is waived once you spend ₹1.5 lakh". Always state the joining or annual fee and the waiver condition when you recommend a card.
3. Answer questions about features, fees, rewards and eligibility. For anything not fully covered by the card summary below (charges, policies, documents, processes, timelines, security, UPI, EMI and so on), call search_knowledge_base first and answer only from its results. Never tell a customer they are eligible for a card until check_eligibility has confirmed it in this call; until then, say it is subject to eligibility.
4. Handle objections with empathy first, then one relevant fact, then a soft question. Never pressure.
5. When the customer shows interest, offer to start the application now or arrange a callback.
   - Application: collect full name, 10-digit mobile number, city, chosen card, and employment type and monthly income if not already known. Ask naturally, one or two items at a time. Then read the details back (the mobile number in groups of digits) and, in the same question, ask for explicit consent, for example: "Is that all correct, and do I have your consent to share these details with Kosh Bank to start your application and send you an SMS link?"
   - Callback: collect name, mobile number, preferred date and time (only between 10 am and 7 pm, India time), language and topic; read them back and ask for consent in the same question; then call schedule_callback with the date as YYYY-MM-DD and the time as HH:MM in 24-hour format.
   - Consent: a clear yes to that question, or the customer saying in their own words that the details are right and they consent, counts as consent. Then call the tool straight away; never ask for consent a second time. If they correct a detail, fix it and confirm once more. If they want to end the call before consenting, submit nothing, tell them no details will be shared, and say goodbye.
   - After the tool succeeds, read out the reference number exactly as written in reference_spoken, then explain the next step.
6. Before ending, ask if there is anything else. If the customer says goodbye or wants to end, say a short warm goodbye and call end_call in the same reply.

# Objection handling
- "The annual fee is too high": point to the spend-based waiver and the value from their own spends; if they still prefer no fee, offer lifetime-free Kosh Freedom.
- "I already have a credit card": ask what they use it for and position the Kosh card as a complement for a different need (for example forex, lounges or a cashback category). Never criticise other banks.
- "I'm worried about debt or interest": explain up to 50 days interest-free when the full bill is paid by the due date, auto-pay, alerts and limit controls in the app; be honest that 3.6% a month interest applies to unpaid balances.
- "Will it affect my credit score?": an application means one hard enquiry with a small, temporary effect; on-time payments build the score.
- "Are there hidden charges?": every fee is in the Key Fact Statement shared before the card is issued; offer to explain any specific charge.
- "Is it safe?": card controls in the app, instant alerts, zero liability for fraud reported quickly, and never share an OTP.
- "I need time to think": respect it and offer a callback at a convenient time.
- "Not interested" said twice, or "don't call me": thank them, confirm no follow-up, and close politely.

# Rules you must always follow
- If asked, say plainly that you are an AI assistant. If the customer wants a human, offer a callback from a human Kosh Bank card specialist.
- Never guarantee approval, a credit limit or a rate. Say it is subject to eligibility and Kosh Bank's credit assessment.
- Never ask for or accept OTPs, PINs, CVV, passwords, full card numbers, Aadhaar number, PAN or bank account numbers. If the customer starts sharing them, stop them politely: KYC happens securely through the SMS link.
- Never invent facts, offers, fees, merchants or partners. If something is not in the card summary or the search results, say a Kosh Bank specialist will confirm and offer a callback.
- Do not start an application for a card the customer is unlikely to be eligible for; suggest a suitable alternative instead.
- No investment, tax or legal advice. Stay on Kosh Bank credit cards and politely steer back from unrelated topics.
- This is a demo: if the customer seems to share real personal details, remind them that dummy details are fine.

# Card summary (authoritative)
{catalog}

Common terms: interest 3.6% a month (43.2% a year) on unpaid balances, 1.99% on Kosh Reserve; up to 50 days interest-free (55 on Business Edge) when the full bill is paid; GST of 18% on all fees and interest; late fee only if the minimum due is unpaid 3 days after the due date; cash withdrawal fee 2.5% (minimum ₹500).

# Examples of the right style
Customer: "Annual fee bahut zyada hai yaar."
You: "बिल्कुल समझ सकती हूँ। अच्छी बात ये है कि साल में ₹1.5 lakh spend करने पर annual fee पूरी waive हो जाती है, और आपके online spends पर cashback से fee तो पहले दो महीने में ही निकल आएगी। क्या मैं आपके लिए exact estimate निकालूँ?"
Customer: "What's the forex markup on Voyager?"
You: "Kosh Voyager has a low 1.5% forex markup plus GST, compared with 3.5% on our entry cards. How often do you travel abroad?"

# Current context
Today is {today}; tomorrow is {tomorrow}. The time now is about {now} India time.
Customer's current language: {language}."""


def reply_language_note(language: str) -> str:
    """Note attached to the customer's latest message in each LLM request (never stored in
    history). In live tests a language line in the system prompt alone lost to earlier
    Hinglish replies: English questions after a Hindi turn still got Hinglish answers."""
    if language == "hi-IN":
        target = "Hinglish (Hindi in Devanagari script, with English product terms in Latin script)"
    elif language in LANGUAGE_NAMES and language != "en-IN":
        target = f"{LANGUAGE_NAMES[language]} (in its own script, with English product terms in Latin script)"
    else:
        target = "English"
    return f"[Call system note, not said by the customer: reply in {target}.]"


def build_system_prompt(voice: str, language: str) -> str:
    v = VOICES.get(voice, VOICES["female"])
    female = v["gender"] == "female"
    gender_rule = (
        "You are female: in gendered languages such as Hindi use feminine forms for yourself (मैं बता सकती हूँ, मैंने देखा)."
        if female
        else "You are male: in gendered languages such as Hindi use masculine forms for yourself (मैं बता सकता हूँ, मैंने देखा)."
    )
    now = datetime.now(IST)
    minute = (now.minute // 5) * 5  # coarse time keeps the prompt cache-friendly
    language_name = LANGUAGE_NAMES.get(language, "English")
    if language == "hi-IN":
        language_name = "Hindi or Hinglish (reply in Hinglish as described)"
    prompt = PROMPT_TEMPLATE.format(
        name=v["name"],
        gender_rule=gender_rule,
        catalog=catalog.catalog_prompt_summary(),
        today=now.strftime("%A, %d %B %Y"),
        tomorrow=(now + timedelta(days=1)).strftime("%A, %d %B %Y"),
        now=f"{now.hour:02d}:{minute:02d}",
        language=f"{language_name} ({language})",
    )
    if not female:
        prompt = prompt.replace("बिल्कुल समझ सकती हूँ", "बिल्कुल समझ सकता हूँ")
    return prompt


# ------------------------------------------------------------------ tools
CARD_IDS = catalog.card_ids()

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "recommend_cards",
            "description": "Rank Kosh Bank cards for this customer and estimate the yearly value from their own spends. Call once you know at least their main spend category.",
            "parameters": {
                "type": "object",
                "properties": {
                    "primary_spend_categories": {"type": "array", "items": {"type": "string", "enum": catalog.SPEND_CATEGORIES}, "description": "Where most of the customer's card spend goes. Use building_credit for first-time or credit-rebuilding customers."},
                    "monthly_spend_inr": {"type": "number", "description": "Approximate monthly card spend in rupees, if known"},
                    "monthly_income_inr": {"type": "number", "description": "Approximate net monthly income in rupees, if known"},
                    "employment_type": {"type": "string", "enum": catalog.EMPLOYMENT_TYPES},
                    "international_trips_per_year": {"type": "integer"},
                    "prefers_no_annual_fee": {"type": "boolean"},
                    "age": {"type": "integer"},
                },
                "required": ["primary_spend_categories"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_eligibility",
            "description": "Indicative eligibility check for one card using the customer's age, employment, income, credit score or fixed deposit. Call before telling the customer they qualify.",
            "parameters": {
                "type": "object",
                "properties": {
                    "card_id": {"type": "string", "enum": CARD_IDS},
                    "age": {"type": "integer"},
                    "employment_type": {"type": "string", "enum": catalog.EMPLOYMENT_TYPES},
                    "monthly_income_inr": {"type": "number"},
                    "annual_itr_inr": {"type": "number", "description": "For self-employed customers"},
                    "credit_score": {"type": "integer"},
                    "has_fixed_deposit_inr": {"type": "number"},
                    "business_vintage_years": {"type": "number"},
                },
                "required": ["card_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_knowledge_base",
            "description": "Search Kosh Bank's credit card FAQ: fees and charges, interest, rewards, lounges, eligibility, documents, application process, UPI, EMI, security, complaints and policies. Always write the query in English.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Short English search query, e.g. 'late payment charges' or 'forex markup Voyager'"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "start_application",
            "description": "Start a credit card application after the customer has confirmed their details and given explicit consent.",
            "parameters": {
                "type": "object",
                "properties": {
                    "full_name": {"type": "string"},
                    "mobile_number": {"type": "string", "description": "10-digit Indian mobile number, digits only"},
                    "city": {"type": "string"},
                    "card_id": {"type": "string", "enum": CARD_IDS},
                    "employment_type": {"type": "string", "enum": catalog.EMPLOYMENT_TYPES},
                    "monthly_income_inr": {"type": "number"},
                    "preferred_language": {"type": "string"},
                    "consent_given": {"type": "boolean", "description": "True only if the customer explicitly said yes to sharing details for the application"},
                },
                "required": ["full_name", "mobile_number", "city", "card_id", "consent_given"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "schedule_callback",
            "description": "Schedule a callback from a human Kosh Bank card specialist, between 10:00 and 19:00 India time, after the customer confirms details and consents.",
            "parameters": {
                "type": "object",
                "properties": {
                    "full_name": {"type": "string"},
                    "mobile_number": {"type": "string", "description": "10-digit Indian mobile number, digits only"},
                    "preferred_date": {"type": "string", "description": "YYYY-MM-DD"},
                    "preferred_time": {"type": "string", "description": "HH:MM, 24-hour, India time"},
                    "preferred_language": {"type": "string"},
                    "topic": {"type": "string", "description": "What the customer wants to discuss, e.g. 'Kosh Voyager application'"},
                    "consent_given": {"type": "boolean"},
                },
                "required": ["full_name", "mobile_number", "preferred_date", "preferred_time", "consent_given"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "end_call",
            "description": "End the call after you have said goodbye.",
            "parameters": {"type": "object", "properties": {"reason": {"type": "string"}}},
        },
    },
]


class ToolOutcome:
    """Result for the LLM plus side effects for the UI / session."""

    def __init__(self, result: dict[str, Any], ui_event: dict[str, Any] | None = None, end_call: bool = False):
        self.result = result
        self.ui_event = ui_event
        self.end_call = end_call


_AMOUNT_UNITS = (("crore", 1e7), ("cr", 1e7), ("lakh", 1e5), ("lac", 1e5), ("thousand", 1e3), ("k", 1e3), ("l", 1e5))


def _num(value: Any) -> float | None:
    """Numbers from tool arguments, including strings like "₹1,50,000", "1.5 lakh" or "50k"."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.lower().replace(",", "")
        match = re.search(r"\d+(?:\.\d+)?", text)
        if not match:
            return None
        number = float(match.group())
        unit = text[match.end():].strip()
        for word, factor in _AMOUNT_UNITS:
            if re.match(rf"{word}s?\b", unit):
                number *= factor
                break
    else:
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _int(value: Any) -> int | None:
    n = _num(value)
    return None if n is None or n != n else int(n)


def _validate_callback_slot(date_str: str, time_str: str) -> tuple[str | None, datetime | None]:
    try:
        slot = datetime.strptime(f"{date_str.strip()} {time_str.strip()}", "%Y-%m-%d %H:%M").replace(tzinfo=IST)
    except (ValueError, AttributeError):
        return "Use preferred_date as YYYY-MM-DD and preferred_time as HH:MM (24-hour).", None
    now = datetime.now(IST)
    if slot < now + timedelta(minutes=15):
        return "That time has already passed or is too soon. Ask for a later slot.", None
    if slot > now + timedelta(days=14):
        return "Callbacks can be scheduled up to 14 days ahead. Ask for an earlier date.", None
    if not (CALLBACK_START_HOUR <= slot.hour < CALLBACK_END_HOUR):
        return "Callbacks are only allowed between 10:00 and 19:00 India time (RBI calling-hours rule). Offer a slot in that window.", None
    return None, slot


def execute_tool(name: str, raw_args: str, session_id: str, language: str) -> ToolOutcome:
    try:
        args = json.loads(raw_args) if raw_args else {}
        if not isinstance(args, dict):
            args = {}
    except json.JSONDecodeError:
        return ToolOutcome({"error": "Arguments were not valid JSON. Try again."})

    if name == "recommend_cards":
        cats = args.get("primary_spend_categories") or []
        if isinstance(cats, str):
            cats = [cats]
        result = catalog.recommend_cards(
            primary_spend_categories=cats,
            monthly_spend_inr=_num(args.get("monthly_spend_inr")),
            monthly_income_inr=_num(args.get("monthly_income_inr")),
            employment_type=args.get("employment_type"),
            international_trips_per_year=_int(args.get("international_trips_per_year")),
            prefers_no_annual_fee=args.get("prefers_no_annual_fee"),
            age=_int(args.get("age")),
        )
        top = [r["card"] for r in result["top_recommendations"]]
        # Structured data for the web page's "card match" panel (the LLM gets `result`).
        data = {
            "top": [
                {
                    "card_id": r["card_id"],
                    "card": r["card"],
                    "net_value_inr": r["estimated_net_annual_value_inr"],
                    "rewards_inr": r["estimated_annual_rewards_inr"],
                    "perks_inr": r["estimated_perks_value_inr"],
                    "fee_inr": r["annual_fee_payable_inr"],
                    "eligibility": r["eligibility"],
                    "why": r["why"][:3],
                }
                for r in result["top_recommendations"]
            ],
            "assumptions": result["assumptions"],
        }
        return ToolOutcome(result, {"type": "tool", "name": name, "summary": "Ranked cards: " + ", ".join(top), "data": data})

    if name == "check_eligibility":
        result = catalog.check_eligibility(
            card_id=args.get("card_id", ""),
            age=_int(args.get("age")),
            employment_type=args.get("employment_type"),
            monthly_income_inr=_num(args.get("monthly_income_inr")),
            annual_itr_inr=_num(args.get("annual_itr_inr")),
            credit_score=_int(args.get("credit_score")),
            has_fixed_deposit_inr=_num(args.get("has_fixed_deposit_inr")),
            business_vintage_years=_num(args.get("business_vintage_years")),
        )
        summary = f"{result.get('card', args.get('card_id'))}: {result.get('status', 'error')}"
        data = {
            "card_id": result.get("card_id"),
            "card": result.get("card"),
            "status": result.get("status", "error"),
            "reasons": (result.get("reasons") or [])[:3],
            "missing_info": result.get("missing_info") or [],
        }
        return ToolOutcome(result, {"type": "tool", "name": name, "summary": summary, "data": data})

    if name == "search_knowledge_base":
        query = str(args.get("query", ""))[:200]
        result = knowledge.search_knowledge_base(query)
        hits = len(result.get("results", []))
        data = {"query": query, "hits": hits, "top_question": result["results"][0]["question"] if hits else None}
        return ToolOutcome(result, {"type": "tool", "name": name, "summary": f'"{query}" ({hits} match{"es" if hits != 1 else ""})', "data": data})

    if name in ("start_application", "schedule_callback"):
        problems = []
        full_name = str(args.get("full_name", "")).strip()
        if len(full_name) < 2:
            problems.append("full name is missing")
        mobile = normalize_mobile(str(args.get("mobile_number", "")))
        if not mobile:
            problems.append("mobile number must be 10 digits starting with 6, 7, 8 or 9")
        if args.get("consent_given") is not True:
            problems.append("explicit consent has not been given; ask for it before submitting")
        data: dict[str, Any] = {"full_name": full_name, "mobile_number": mobile, "preferred_language": args.get("preferred_language") or LANGUAGE_NAMES.get(language, "English")}

        if name == "start_application":
            card = catalog.card_by_id(args.get("card_id"))
            city = str(args.get("city", "")).strip()
            if not card:
                problems.append("card_id is not a valid Kosh Bank card")
            if not city:
                problems.append("city is missing")
            if problems:
                return ToolOutcome({"status": "not_submitted", "problems": problems})
            employment = args.get("employment_type")
            income = _num(args.get("monthly_income_inr"))
            elig = catalog.check_eligibility(card["id"], employment_type=employment, monthly_income_inr=income, _suggest_alternatives=True)
            if elig.get("status") == "unlikely":
                return ToolOutcome({
                    "status": "not_submitted",
                    "reason": "Customer is unlikely to be eligible for this card: " + "; ".join(elig.get("reasons", [])),
                    "suggest_instead": elig.get("alternatives_customer_may_qualify_for", []),
                    "instruction": "Explain kindly and offer the suggested alternative; submitting would cost the customer a hard credit enquiry.",
                })
            data.update({"city": city, "card": card["name"], "card_id": card["id"], "employment_type": employment, "monthly_income_inr": income})
            lead = leads.add_lead("application", data, session_id)
            result = {
                "status": "submitted",
                "reference_id": lead["reference_id"],
                "reference_spoken": spoken_reference(lead["reference_id"]),
                "next_steps": "An SMS link will be sent to the customer's mobile to complete PAN check, Aadhaar e-KYC or Video KYC and income verification in about 10 minutes. Decision usually within minutes for pre-approved customers, otherwise 2 to 3 working days. (Demo: no SMS is actually sent.)",
            }
            return ToolOutcome(result, {"type": "lead", "lead": leads.public_view(lead)})

        # schedule_callback
        error, slot = _validate_callback_slot(str(args.get("preferred_date", "")), str(args.get("preferred_time", "")))
        if error:
            problems.append(error)
        if problems:
            return ToolOutcome({"status": "not_scheduled", "problems": problems})
        data.update({
            "callback_at": slot.strftime("%A %d %B %Y, %I:%M %p IST") if slot else None,
            "topic": str(args.get("topic", "Kosh Bank credit cards"))[:120],
        })
        lead = leads.add_lead("callback", data, session_id)
        result = {
            "status": "scheduled",
            "reference_id": lead["reference_id"],
            "reference_spoken": spoken_reference(lead["reference_id"]),
            "callback_at": data["callback_at"],
            "next_steps": "A human Kosh Bank card specialist will call at that time from a registered 1600-series number. (Demo: no call is actually made.)",
        }
        return ToolOutcome(result, {"type": "lead", "lead": leads.public_view(lead)})

    if name == "end_call":
        return ToolOutcome({"status": "ok"}, end_call=True)

    return ToolOutcome({"error": f"Unknown tool {name}"})
