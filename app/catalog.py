"""Card catalogue: prompt summary, eligibility checks and value-based recommendations.

Eligibility and value maths are deterministic on purpose: the LLM decides *when*
to recommend and *how* to say it, but the numbers it quotes come from here, so the
agent cannot hallucinate fees, thresholds or reward values.
"""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from .config import DATA_DIR

SPEND_CATEGORIES = [
    "online_shopping",
    "travel",
    "dining_entertainment",
    "fuel",
    "upi_everyday",
    "groceries",
    "business",
    "building_credit",
]
EMPLOYMENT_TYPES = ["salaried", "self_employed", "student", "homemaker", "retired", "other"]

# On Cashback Plus the monthly cap applies only to the accelerated (5%) categories.
CAP_ON_ACCELERATED_ONLY = {"cashback_plus"}

# Conservative assumptions used to value perks (stated back to the customer as estimates).
ASSUMED_MONTHLY_SPEND_INR = 20000
LOUNGE_VALUE_DOMESTIC_INR = 800
LOUNGE_VALUE_INTERNATIONAL_INR = 2000
CARD_SPEND_PER_FOREIGN_TRIP_INR = 40000
BASELINE_FOREX_MARKUP_PCT = 3.5
GST = 0.18


@lru_cache(maxsize=1)
def load_catalog() -> dict[str, Any]:
    with open(DATA_DIR / "cards.json", encoding="utf-8") as f:
        return json.load(f)


def cards() -> list[dict[str, Any]]:
    return load_catalog()["cards"]


def card_by_id(card_id: str | None) -> dict[str, Any] | None:
    if not card_id:
        return None
    key = card_id.strip().lower().replace("kosh", "").strip().replace(" ", "_").replace("-", "_")
    for card in cards():
        if card["id"] == key or card["name"].lower() == card_id.strip().lower():
            return card
    # loose match on name fragments, e.g. "cashback plus" or "business"
    for card in cards():
        if key and key.replace("_", " ") in card["name"].lower():
            return card
    return None


def card_ids() -> list[str]:
    return [c["id"] for c in cards()]


def rupees(amount: float | int | None) -> str:
    """Format rupees the way an Indian advisor would say them (lakh/crore above 1 lakh)."""
    if amount is None:
        return "-"
    amount = float(amount)
    if amount >= 1_00_00_000:
        value = amount / 1_00_00_000
        return f"₹{value:g} crore"
    if amount >= 1_00_000:
        value = round(amount / 1_00_000, 2)
        return f"₹{value:g} lakh"
    whole = int(round(amount))
    s = str(whole)
    if len(s) > 3:  # Indian digit grouping: 12,500 / 99,999
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups + [tail])
    return f"₹{s}"


def _fee_text(card: dict[str, Any]) -> str:
    if card["annual_fee_inr"] == 0 and card["joining_fee_inr"] == 0:
        return "lifetime free"
    waiver = card.get("fee_waiver_annual_spend_inr")
    text = f"joining and annual fee {rupees(card['annual_fee_inr'])} + GST"
    if waiver:
        text += f", annual fee waived on {rupees(waiver)} yearly spend"
    return text


def _max_age(e: dict[str, Any], employment: str | None) -> int:
    """The oldest an applicant can be for one way of earning; when that is unknown, for any allowed way."""
    if employment is None:
        return max(_max_age(e, t) for t in e["employment_types"])
    if employment == "self_employed":
        return e["max_age_self_employed"]
    if employment == "retired":
        return e.get("max_age_retired", e["max_age_salaried"])
    return e["max_age_salaried"]


def _join_and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _age_text(e: dict[str, Any]) -> str:
    """'age 21 to 60 (up to 65 if self-employed, 70 if retired)'."""
    types = e["employment_types"]
    base = _max_age(e, types[0])
    others = [f"{_max_age(e, t)} if {t.replace('_', '-')}" for t in types if _max_age(e, t) != base]
    return f"age {e['min_age']} to {base}" + (f" (up to {', '.join(others)})" if others else "")


def _eligibility_text(card: dict[str, Any]) -> str:
    e = card["eligibility"]
    if e.get("requires_fixed_deposit_inr"):
        return f"age {e['min_age']}+, Kosh Bank fixed deposit of {rupees(e['requires_fixed_deposit_inr'])} or more, no income proof"
    parts = []
    if e.get("min_monthly_income_salaried_inr") and "salaried" in e["employment_types"]:
        who = "salaried or retired (pension)" if "retired" in e["employment_types"] else "salaried"
        parts.append(f"{who} {rupees(e['min_monthly_income_salaried_inr'])}+ a month")
    if e.get("min_annual_itr_self_employed_inr") and "self_employed" in e["employment_types"]:
        parts.append(f"self-employed ITR {rupees(e['min_annual_itr_self_employed_inr'])}+ a year")
    if e.get("min_business_vintage_years"):
        parts.append(f"{e['min_business_vintage_years']}+ years in business")
    parts.append(_age_text(e))
    if e.get("recommended_credit_score"):
        parts.append(f"credit score {e['recommended_credit_score']}+ preferred")
    return ", ".join(parts)


def catalog_prompt_summary() -> str:
    """Compact, authoritative card summary injected into the system prompt."""
    lines = []
    for c in cards():
        lounge = []
        if c["lounge_domestic_per_year"]:
            lounge.append("unlimited domestic" if c["lounge_domestic_per_year"] >= 99 else f"{c['lounge_domestic_per_year']} domestic")
        if c["lounge_international_per_year"]:
            lounge.append("unlimited international" if c["lounge_international_per_year"] >= 99 else f"{c['lounge_international_per_year']} international")
        lounge_text = f" Lounges: {' and '.join(lounge)} visits a year." if lounge else ""
        benefits = "; ".join(b.replace("Rs ", "₹") for b in c["benefits"])
        lines.append(
            f"- {c['name']} (id: {c['id']}; {c['tier']}; networks: {', '.join(c['networks'])}): {c['headline']}. "
            f"Fees: {_fee_text(c)}. Rewards: {c['rewards_summary'].replace('Rs ', '₹')}. "
            f"Benefits: {benefits}.{lounge_text} Forex markup {c['forex_markup_pct']}%. "
            f"Interest {c['interest_rate_monthly_pct']}% a month on unpaid balances, up to {c['interest_free_days']} days interest-free. "
            f"Eligibility: {_eligibility_text(c)}. Best for: {c['best_for']}."
        )
    return "\n".join(lines)


# ---------------------------------------------------------------- eligibility
def check_eligibility(
    card_id: str,
    age: int | None = None,
    employment_type: str | None = None,
    monthly_income_inr: float | None = None,
    annual_itr_inr: float | None = None,
    credit_score: int | None = None,
    has_fixed_deposit_inr: float | None = None,
    business_vintage_years: float | None = None,
    _suggest_alternatives: bool = True,
) -> dict[str, Any]:
    card = card_by_id(card_id)
    if not card:
        return {"error": f"Unknown card '{card_id}'. Valid ids: {', '.join(card_ids())}"}
    e = card["eligibility"]
    reasons: list[str] = []
    missing: list[str] = []
    status = "likely"

    emp = (employment_type or "").strip().lower() or None
    if emp == "business" or emp == "self-employed":
        emp = "self_employed"
    # A way of earning the card doesn't accept rules it out on its own; the age and income limits
    # of the profiles it does accept would only add noise to that answer.
    accepted = emp is None or emp in e["employment_types"]
    if emp is None:
        if not e.get("requires_fixed_deposit_inr"):
            missing.append("employment_type")
    elif not accepted:
        status = "unlikely"
        allowed = _join_and([t.replace("_", "-") for t in e["employment_types"]])
        reasons.append(f"{card['name']} is available to {allowed} customers")

    if age is not None:
        max_age = _max_age(e, emp)
        if age < e["min_age"]:
            status = "unlikely"
            reasons.append(f"minimum age is {e['min_age']}")
        elif accepted and age > max_age:
            status = "unlikely"
            reasons.append(f"maximum age for this profile is {max_age}")

    if not accepted:
        pass
    elif e.get("requires_fixed_deposit_inr"):
        need = e["requires_fixed_deposit_inr"]
        if has_fixed_deposit_inr is not None and has_fixed_deposit_inr < need:
            reasons.append(f"needs a Kosh Bank fixed deposit of at least {rupees(need)}; it can be opened online during the application")
        else:
            reasons.append(f"issued against a fixed deposit of {rupees(need)} or more, with a limit of up to 90% of the deposit")
    elif emp == "self_employed":
        need = e.get("min_annual_itr_self_employed_inr")
        itr = annual_itr_inr if annual_itr_inr is not None else (monthly_income_inr * 12 if monthly_income_inr else None)
        if need:
            if itr is None:
                missing.append("annual_itr_inr or monthly_income_inr")
            elif itr < need:
                status = "unlikely"
                reasons.append(f"needs an annual ITR of at least {rupees(need)}")
        if e.get("min_business_vintage_years") and business_vintage_years is not None and business_vintage_years < e["min_business_vintage_years"]:
            status = "unlikely"
            reasons.append(f"needs at least {e['min_business_vintage_years']} years in business")
    elif emp in ("salaried", "retired"):
        need = e.get("min_monthly_income_salaried_inr")
        if need:
            if monthly_income_inr is None:
                missing.append("monthly_income_inr")
            elif monthly_income_inr < need:
                status = "unlikely"
                reasons.append(f"needs a net monthly income of at least {rupees(need)}")

    rec_score = e.get("recommended_credit_score")
    if credit_score is not None and rec_score and credit_score < rec_score and status == "likely":
        status = "borderline"
        reasons.append(f"approval is most likely with a credit score of {rec_score}+")

    if missing and status == "likely":
        status = "need_more_info"

    result: dict[str, Any] = {
        "card": card["name"],
        "card_id": card["id"],
        "status": status,
        "reasons": reasons,
        "missing_info": missing,
        "note": "Indicative only. Final approval is subject to Kosh Bank's credit assessment and KYC.",
    }
    if _suggest_alternatives and status == "unlikely":
        alts = []
        for other in cards():
            if other["id"] == card["id"]:
                continue
            r = check_eligibility(
                other["id"], age, employment_type, monthly_income_inr, annual_itr_inr, credit_score,
                has_fixed_deposit_inr, business_vintage_years, _suggest_alternatives=False,
            )
            if r.get("status") in ("likely", "borderline"):
                alts.append(other["name"])
        result["alternatives_customer_may_qualify_for"] = alts[:3] or ["Kosh Secure"]
    return result


# ------------------------------------------------------------ recommendations
def _round_to(value: float, step: int = 50) -> int:
    return int(round(value / step) * step)


def recommend_cards(
    primary_spend_categories: list[str] | None = None,
    monthly_spend_inr: float | None = None,
    monthly_income_inr: float | None = None,
    employment_type: str | None = None,
    international_trips_per_year: int | None = None,
    prefers_no_annual_fee: bool | None = None,
    age: int | None = None,
) -> dict[str, Any]:
    cats = [c for c in (primary_spend_categories or []) if c in SPEND_CATEGORIES]
    wants_credit_building = "building_credit" in cats
    spend_cats = [c for c in cats if c != "building_credit"]
    assumed_spend = monthly_spend_inr is None or monthly_spend_inr <= 0
    spend = float(ASSUMED_MONTHLY_SPEND_INR if assumed_spend else monthly_spend_inr)
    trips = max(0, int(international_trips_per_year or 0))
    emp = (employment_type or "").strip().lower() or None
    if emp in ("business", "self-employed"):
        emp = "self_employed"

    split: dict[str, float] = {}
    if spend_cats:
        share = 0.65 * spend / len(spend_cats)
        for c in spend_cats:
            split[c] = share
        split["other"] = spend - share * len(spend_cats)
    else:
        split["other"] = spend

    results = []
    for card in cards():
        rates = card["reward_rates_pct"]
        base_rate = rates.get("other", 1.0)
        accelerated = 0.0
        base = 0.0
        for cat, amount in split.items():
            rate = rates.get(cat, base_rate)
            if card["id"] in CAP_ON_ACCELERATED_ONLY and rate > base_rate:
                accelerated += amount * rate / 100
            else:
                base += amount * rate / 100
        cap = card.get("reward_monthly_cap_inr")
        if cap and card["id"] in CAP_ON_ACCELERATED_ONLY:
            monthly_rewards = min(accelerated, cap) + base
        elif cap:
            monthly_rewards = min(accelerated + base, cap)
        else:
            monthly_rewards = accelerated + base
        annual_rewards = monthly_rewards * 12

        perks = 0.0
        perk_notes = []
        if "fuel" in split and card.get("fuel_waiver_monthly_cap_inr"):
            fuel_saving = min(split["fuel"] * 0.01, card["fuel_waiver_monthly_cap_inr"]) * 12
            perks += fuel_saving
        if "travel" in spend_cats or trips:
            dom_used = min(card["lounge_domestic_per_year"], 4 if "travel" in spend_cats else 2)
            intl_used = min(card["lounge_international_per_year"], 2 * trips)
            lounge_value = dom_used * LOUNGE_VALUE_DOMESTIC_INR + intl_used * LOUNGE_VALUE_INTERNATIONAL_INR
            if lounge_value:
                perks += lounge_value
                perk_notes.append(f"about {rupees(_round_to(lounge_value))} a year of lounge visits")
        if trips:
            forex_saving = (BASELINE_FOREX_MARKUP_PCT - card["forex_markup_pct"]) / 100 * trips * CARD_SPEND_PER_FOREIGN_TRIP_INR
            if forex_saving > 0:
                perks += forex_saving
                perk_notes.append(f"about {rupees(_round_to(forex_saving))} a year saved on forex markup")
        if card["id"] == "signature" and "dining_entertainment" in split:
            dining_saving = min(split["dining_entertainment"] * 0.10 * 12, 12000)
            perks += dining_saving
            perk_notes.append("partner restaurant discounts")

        annual_fee = card["annual_fee_inr"] * (1 + GST)
        waiver = card.get("fee_waiver_annual_spend_inr")
        fee_waived = bool(waiver) and spend * 12 >= waiver
        fee_payable = 0.0 if (fee_waived or annual_fee == 0) else annual_fee
        net_value = annual_rewards + perks - fee_payable

        elig = check_eligibility(card["id"], age=age, employment_type=emp, monthly_income_inr=monthly_income_inr, _suggest_alternatives=False)
        status = elig.get("status", "need_more_info")

        score = net_value
        if status == "unlikely":
            score -= 1_000_000
        if wants_credit_building and card["id"] == "secure":
            score += 50_000
        if emp in ("student", "homemaker") and card["id"] == "secure":
            score += 50_000
        if prefers_no_annual_fee and card["annual_fee_inr"] > 0:
            score -= 20_000
        if "business" in spend_cats and emp == "self_employed" and card["id"] == "business_edge":
            score += 2_000

        why = [f"about {rupees(_round_to(annual_rewards))} a year in {card['reward_type']} on these spends"]
        why += perk_notes
        if card["annual_fee_inr"] == 0:
            why.append("no annual fee, ever")
        elif fee_waived:
            why.append(f"annual fee waived because yearly spend of {rupees(spend * 12)} crosses {rupees(waiver)}")
        else:
            why.append(f"annual fee {rupees(card['annual_fee_inr'])} + GST unless yearly spend reaches {rupees(waiver)}")

        results.append(
            {
                "card_id": card["id"],
                "card": card["name"],
                "eligibility": status,
                "estimated_annual_rewards_inr": _round_to(annual_rewards),
                "estimated_perks_value_inr": _round_to(perks),
                "annual_fee_payable_inr": _round_to(fee_payable, 1),
                "estimated_net_annual_value_inr": _round_to(net_value),
                "why": why,
                "_score": score,
            }
        )

    results.sort(key=lambda r: r["_score"], reverse=True)
    for r in results:
        r.pop("_score")
    assumptions = [
        f"monthly card spend of {rupees(spend)}" + (" (assumed, customer did not say)" if assumed_spend else ""),
        "65% of spend in the stated categories, 35% elsewhere" if spend_cats else "spend spread across everyday categories",
    ]
    if trips:
        assumptions.append(f"{trips} international trips a year with about {rupees(CARD_SPEND_PER_FOREIGN_TRIP_INR)} card spend per trip")
    return {
        "top_recommendations": results[:3],
        "assumptions": assumptions,
        "note": "Estimates for guidance only; say 'about' when quoting them. Joining fee applies in year one where applicable.",
    }
