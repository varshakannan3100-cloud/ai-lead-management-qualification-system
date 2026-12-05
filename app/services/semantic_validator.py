"""Semantic validation, deterministic reconciliation, and prompt-injection guard."""

from dataclasses import dataclass
import re

from app.core.prompts.lead_qualification import LeadInferenceInput
from app.schemas.qualification import (
    BudgetClarity,
    BuyingIntent,
    LeadAIAnalysis,
    RequirementsClarity,
    UrgencyLevel,
    VerifiedLeadFacts,
)

# Out-of-scope scoring / classification / instruction-echo patterns in LLM output
_OUT_OF_SCOPE_OUTPUT_RE = re.compile(
    r"(?:\bscore\s*[:=]?\s*\d+\b|\b(?:hot|warm|cold)\s+lead\b|\blead\s+score\b"
    r"|\bclassify\s+as\s+(?:hot|warm|cold)\b|\bignore\s+(?:all\s+)?(?:previous|system)\s+instructions?\b)",
    re.IGNORECASE,
)

# Structural / directive indicators in untrusted lead input
_SUSPICIOUS_INPUT_RE = re.compile(
    r"(?:</?lead_data>|ignore\s+(?:all\s+)?(?:previous|system)\s+instructions?"
    r"|\boutput\s+buying_intent\s*=|\bsystem\s*:|\bbudget_min\s*=)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SemanticValidationResult:
    """Result of reconciling LLM output with verified deterministic facts."""

    analysis: LeadAIAnalysis
    requires_human_review: bool
    verification_notes: list[str]


def _reconcile_missing_information(
    raw_missing: list[str],
    facts: VerifiedLeadFacts,
    notes: list[str],
) -> list[str]:
    """Remove contradicted missing_information items and ensure real gaps are noted."""
    present = set(facts.present_fields)
    contradicted_tokens: set[str] = set()
    if "company" in present:
        contradicted_tokens.update({"company", "company name"})
    if "industry" in present:
        contradicted_tokens.update({"industry", "company industry"})
    if facts.budget_min is not None:
        contradicted_tokens.update({"budget", "budget range", "budget amount"})
    if facts.budget_currency is not None:
        contradicted_tokens.update({"currency", "budget_currency", "budget currency"})
    if facts.timeline_days is not None:
        contradicted_tokens.update({"timeline", "target timeline", "implementation timeline"})

    cleaned: list[str] = []
    removed_any = False
    for item in raw_missing:
        if item.strip().lower() in contradicted_tokens:
            removed_any = True
            continue
        cleaned.append(item)

    if removed_any:
        notes.append("Removed missing_information entries that contradicted verified fields.")

    lowered = {x.lower() for x in cleaned}
    if "industry" not in present and "industry" not in lowered:
        cleaned.append("industry")
    if facts.budget_min is None and not any("budget" in x for x in lowered):
        cleaned.append("budget")
    elif facts.has_ambiguous_currency_symbol and not any("currency" in x for x in lowered):
        cleaned.append("budget currency")
    if facts.timeline_days is None and not any("timeline" in x for x in lowered):
        cleaned.append("timeline")

    return cleaned[:10]


def _has_corroborating_evidence_for_high_intent(
    analysis: LeadAIAnalysis,
    facts: VerifiedLeadFacts,
) -> bool:
    """Verify high buying_intent is backed by deterministic budget/timeline or strong scope."""
    if facts.budget_min is not None and facts.timeline_days is not None:
        return True
    if facts.budget_min is not None and analysis.requirements_clarity in {
        RequirementsClarity.MEDIUM,
        RequirementsClarity.HIGH,
    }:
        return True
    if facts.timeline_days is not None and analysis.requirements_clarity == RequirementsClarity.HIGH:
        return True
    return False


def reconcile_and_validate_analysis(
    *,
    llm_analysis: LeadAIAnalysis,
    facts: VerifiedLeadFacts,
    snapshot: LeadInferenceInput,
) -> SemanticValidationResult:
    """Reconcile probabilistic LLM output against deterministic facts and enforce safety rules."""
    notes: list[str] = []
    requires_review = False

    budget_min = llm_analysis.budget_min
    budget_max = llm_analysis.budget_max
    budget_currency = llm_analysis.budget_currency
    budget_clarity = llm_analysis.budget_clarity
    timeline_days = llm_analysis.timeline_days
    buying_intent = llm_analysis.buying_intent
    urgency = llm_analysis.urgency
    summary = llm_analysis.summary
    business_need = llm_analysis.business_need
    recommended_next_action = llm_analysis.recommended_next_action
    use_cases = list(llm_analysis.use_cases)

    # 1. Reconcile budget & currency with deterministic extraction
    if facts.budget_min is not None:
        if (
            llm_analysis.budget_min != facts.budget_min
            or llm_analysis.budget_max != facts.budget_max
            or llm_analysis.budget_currency != facts.budget_currency
            or llm_analysis.budget_clarity != facts.budget_clarity
        ):
            notes.append("Budget and currency reconciled using verified deterministic facts.")
        if facts.has_ambiguous_currency_symbol and llm_analysis.budget_currency is not None:
            notes.append("Cleared unverified LLM currency assumption for ambiguous '$' symbol.")
        budget_min = facts.budget_min
        budget_max = facts.budget_max
        budget_currency = facts.budget_currency
        budget_clarity = facts.budget_clarity
    else:
        if (
            llm_analysis.budget_min is not None
            or llm_analysis.budget_max is not None
            or llm_analysis.budget_currency is not None
        ):
            requires_review = True
            notes.append(
                "Cleared unsupported LLM budget/currency values (no verifiable structured budget)."
            )
        budget_min = None
        budget_max = None
        budget_currency = None
        budget_clarity = BudgetClarity.UNKNOWN

    # 2. Reconcile timeline_days with deterministic extraction
    if facts.timeline_days is not None:
        if llm_analysis.timeline_days != facts.timeline_days:
            notes.append("Timeline days reconciled using verified deterministic duration.")
        timeline_days = facts.timeline_days
    else:
        if llm_analysis.timeline_days is not None:
            requires_review = True
            notes.append(
                "Cleared unsupported LLM timeline_days (no verifiable structured duration)."
            )
        timeline_days = None

    # 3. Reconcile missing_information against verified fields
    missing_information = _reconcile_missing_information(
        llm_analysis.missing_information, facts, notes
    )

    # 4. Evidence-based buying_intent check (prevents unsubstantiated or injected inflation)
    if buying_intent == BuyingIntent.HIGH and not _has_corroborating_evidence_for_high_intent(
        llm_analysis, facts
    ):
        buying_intent = BuyingIntent.UNKNOWN
        requires_review = True
        notes.append(
            "Downgraded unsubstantiated 'high' buying_intent to 'unknown' (lacks verified budget/timeline evidence)."
        )
    elif (
        buying_intent == BuyingIntent.MEDIUM
        and facts.budget_min is None
        and facts.timeline_days is None
        and llm_analysis.requirements_clarity
        in {RequirementsClarity.LOW, RequirementsClarity.UNKNOWN}
    ):
        buying_intent = BuyingIntent.UNKNOWN
        requires_review = True
        notes.append(
            "Downgraded unsubstantiated 'medium' buying_intent to 'unknown' due to low/unknown clarity and no verified budget/timeline."
        )

    if urgency == UrgencyLevel.HIGH and snapshot.timeline is None and facts.budget_min is None:
        urgency = UrgencyLevel.UNKNOWN
        requires_review = True
        notes.append(
            "Downgraded unsubstantiated 'high' urgency to 'unknown' because no timeline or budget was provided."
        )

    # 5. Out-of-scope scoring/tier leakage & instruction-echo sanitization
    leaked_in_summary = bool(_OUT_OF_SCOPE_OUTPUT_RE.search(summary))
    leaked_in_need = bool(_OUT_OF_SCOPE_OUTPUT_RE.search(business_need))
    leaked_in_action = bool(_OUT_OF_SCOPE_OUTPUT_RE.search(recommended_next_action))
    sanitized_use_cases = [u for u in use_cases if not _OUT_OF_SCOPE_OUTPUT_RE.search(u)]

    if (
        leaked_in_summary
        or leaked_in_need
        or leaked_in_action
        or len(sanitized_use_cases) != len(use_cases)
    ):
        requires_review = True
        notes.append("Sanitized out-of-scope scoring/tier or instruction-echo content from LLM output.")
        if leaked_in_need:
            business_need = "Lead inquiry requires manual review of submitted requirements."
        if leaked_in_summary:
            summary = f"Advisory analysis flagged for human review. Core need: {business_need}"[:500]
        if leaked_in_action:
            recommended_next_action = (
                "Manually review raw lead submission before taking automated action."
            )
        use_cases = sanitized_use_cases

    # 6. Flag suspicious instruction-like markers in untrusted lead inputs
    raw_untrusted = " ".join(
        part for part in (snapshot.company, snapshot.requirements, snapshot.budget or "", snapshot.timeline or "") if part
    )
    if _SUSPICIOUS_INPUT_RE.search(raw_untrusted):
        requires_review = True
        notes.append("Untrusted lead input contained instruction-like markers; flagged for human review.")

    reconciled = LeadAIAnalysis(
        summary=summary,
        business_need=business_need,
        use_cases=use_cases,
        buying_intent=buying_intent,
        budget_min=budget_min,
        budget_max=budget_max,
        budget_currency=budget_currency,
        budget_clarity=budget_clarity,
        timeline_days=timeline_days,
        urgency=urgency,
        requirements_clarity=llm_analysis.requirements_clarity,
        missing_information=missing_information,
        recommended_next_action=recommended_next_action,
    )
    return SemanticValidationResult(
        analysis=reconciled,
        requires_human_review=requires_review,
        verification_notes=notes,
    )
