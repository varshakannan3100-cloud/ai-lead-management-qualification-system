"""Deterministic Python extraction for explicit lead budget and timeline fields.

This module intentionally parses ONLY the structured `budget` and `timeline`
fields (never free-text `requirements`) so embedded prompt-injection text cannot
spoof verified numeric facts.
"""

import re

from app.schemas.qualification import BudgetClarity, VerifiedLeadFacts

# Unambiguous currency codes/words -> ISO 4217 code.
# Bare '$' is intentionally excluded because it is shared across USD, CAD, AUD, SGD, etc.
_EXPLICIT_ISO_RE = re.compile(r"\b(USD|EUR|GBP|INR|CAD|AUD|SGD|AED|JPY|CHF)\b", re.IGNORECASE)
_UNAMBIGUOUS_SYMBOL_MAP: tuple[tuple[str, str], ...] = (
    ("₹", "INR"),
    ("€", "EUR"),
    ("£", "GBP"),
)
_RS_PREFIX_RE = re.compile(r"(?:^|\b)(?:rs\.?|inr)\s*(?=\d)", re.IGNORECASE)

_NUMBER_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9.])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s*([km])?(?![A-Za-z0-9.])", re.IGNORECASE)
_RANGE_CONNECTOR_RE = re.compile(r"^\s*(?:-|–|—|to)\s*$", re.IGNORECASE)

_DURATION_RE = re.compile(
    r"^\s*(?:in|within|approx\.?|approximately)?\s*(\d{1,4})\s*"
    r"(day|days|d|week|weeks|wk|wks|month|months|mo|mos|year|years|yr|yrs)\s*$",
    re.IGNORECASE,
)

_UNIT_TO_DAYS: dict[str, int] = {
    "d": 1,
    "day": 1,
    "days": 1,
    "wk": 7,
    "wks": 7,
    "week": 7,
    "weeks": 7,
    "mo": 30,
    "mos": 30,
    "month": 30,
    "months": 30,
    "yr": 365,
    "yrs": 365,
    "year": 365,
    "years": 365,
}


def _parse_numeric_token(match: re.Match[str]) -> float:
    """Convert a matched numeric token (supporting commas and k/m suffixes) to float."""
    whole = match.group(1).replace(",", "")
    frac = match.group(2)
    suffix = (match.group(3) or "").lower()
    value = float(f"{whole}.{frac}" if frac else whole)
    if suffix == "k":
        value *= 1_000.0
    elif suffix == "m":
        value *= 1_000_000.0
    return value


def extract_budget_facts(
    budget_text: str | None,
) -> tuple[float | None, float | None, str | None, BudgetClarity, bool]:
    """Deterministically parse explicit budget amounts/ranges and currency."""
    if not budget_text or not budget_text.strip():
        return None, None, None, BudgetClarity.UNKNOWN, False

    text = budget_text.strip()

    # 1. Identify unambiguous currency
    currency: str | None = None
    iso_matches = {m.group(1).upper() for m in _EXPLICIT_ISO_RE.finditer(text)}
    if len(iso_matches) == 1:
        currency = next(iter(iso_matches))
    elif len(iso_matches) > 1:
        # Conflicting currencies in one field -> treat conservatively
        return None, None, None, BudgetClarity.UNKNOWN, False

    if currency is None:
        for symbol, iso_code in _UNAMBIGUOUS_SYMBOL_MAP:
            if symbol in text:
                currency = iso_code
                break

    if currency is None and _RS_PREFIX_RE.search(text):
        currency = "INR"

    has_ambiguous_dollar = "$" in text and currency is None

    # 2. Extract 1 number or 2-number range connected cleanly by '-', 'to', etc.
    matches = list(_NUMBER_TOKEN_RE.finditer(text))
    if not matches:
        return None, None, None, BudgetClarity.UNKNOWN, has_ambiguous_dollar

    if len(matches) == 1:
        amount = _parse_numeric_token(matches[0])
        clarity = BudgetClarity.CLEAR if currency is not None else BudgetClarity.PARTIAL
        return amount, amount, currency, clarity, has_ambiguous_dollar

    if len(matches) == 2:
        between = text[matches[0].end() : matches[1].start()]
        # Allow optional currency symbol right before second number (e.g. "$12,000 - $18,000")
        between_clean = re.sub(r"[$₹€£]", "", between)
        if _RANGE_CONNECTOR_RE.match(between_clean):
            low = _parse_numeric_token(matches[0])
            high = _parse_numeric_token(matches[1])
            if low <= high:
                clarity = BudgetClarity.CLEAR if currency is not None else BudgetClarity.PARTIAL
                return low, high, currency, clarity, has_ambiguous_dollar

    # Multiple unrelated numbers or reversed range -> conservative fallback
    return None, None, None, BudgetClarity.UNKNOWN, has_ambiguous_dollar


def extract_timeline_days(timeline_text: str | None) -> int | None:
    """Convert explicitly stated durations (days/weeks/months/years) into integer days."""
    if not timeline_text or not timeline_text.strip():
        return None
    match = _DURATION_RE.match(timeline_text.strip())
    if not match:
        return None
    count = int(match.group(1))
    unit = match.group(2).lower()
    days = count * _UNIT_TO_DAYS[unit]
    if days < 0 or days > 3650:
        return None
    return days


def extract_deterministic_facts(
    *,
    company: str,
    industry: str | None,
    budget: str | None,
    timeline: str | None,
) -> VerifiedLeadFacts:
    """Extract all verified deterministic facts from structured lead fields."""
    b_min, b_max, currency, b_clarity, ambiguous_symbol = extract_budget_facts(budget)
    t_days = extract_timeline_days(timeline)

    present_fields: list[str] = []
    if company and company.strip():
        present_fields.append("company")
    if industry and industry.strip():
        present_fields.append("industry")
    if budget and budget.strip():
        present_fields.append("budget")
    if timeline and timeline.strip():
        present_fields.append("timeline")

    return VerifiedLeadFacts(
        budget_min=b_min,
        budget_max=b_max,
        budget_currency=currency,
        budget_clarity=b_clarity,
        timeline_days=t_days,
        has_ambiguous_currency_symbol=ambiguous_symbol,
        present_fields=present_fields,
    )
