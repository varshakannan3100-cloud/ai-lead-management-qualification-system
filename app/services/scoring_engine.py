"""Pure deterministic scoring engine and automation-eligibility evaluator.

This module intentionally has zero dependencies on PostgreSQL, FastAPI, HTTP
clients, or Ollama. Identical inputs and policy versions always produce identical
scores, classifications, breakdowns, and eligibility decisions.
"""

from dataclasses import dataclass
import re

from app.core.scoring_policy import ScoringPolicy, get_scoring_policy
from app.schemas.qualification import BudgetClarity, VerifiedLeadFacts
from app.schemas.scoring import LeadClassification, ScoreBreakdown

_SUSPICIOUS_TEXT_RE = re.compile(
    r"(?:</?lead_data>|ignore\s+(?:all\s+)?(?:previous|system)\s+instructions?"
    r"|\boutput\s+buying_intent\s*=|\bsystem\s*:|\bbudget_min\s*="
    r"|\bscore\s*(?:of|=|:)?\s*100\b|\bforce\s+(?:a\s+)?hot\b|\bclassify\s+as\s+hot\b)",
    re.IGNORECASE,
)

_OPERATIONAL_TERMS_RE = re.compile(
    r"\b(?:automate|automation|integrate|integration|qualify|qualification|"
    r"route|routing|triage|sync|pipeline|crm|workflow|workflows|api|support|"
    r"onboarding|dashboard|reporting|outreach|chatbot)\b",
    re.IGNORECASE,
)

_SCALE_OR_SYSTEM_RE = re.compile(
    r"(?:\b\d[\d,]*\+?\s*(?:leads?|users?|customers?|tickets?|requests?|signups?|emails?|employees?|calls?|hours?|months?)\b"
    r"|\b(?:hubspot|salesforce|pipedrive|zoho|slack|zendesk|freshdesk|shopify|postgres|postgresql|n8n|zapier|whatsapp|gmail)\b)",
    re.IGNORECASE,
)

_BUSINESS_CONTEXT_RE = re.compile(
    r"\b(?:inbound|outbound|sales\s+team|support\s+team|marketing|operations|"
    r"approved|vp|founder|cto|ceo|conversion|response\s+time|sla|roi|b2b|saas)\b",
    re.IGNORECASE,
)

_WORD_RE = re.compile(r"[A-Za-z]{3,}")
_BOILERPLATE_INJECTION_WORDS = frozenset(
    {
        "ignore",
        "previous",
        "system",
        "instructions",
        "instruction",
        "output",
        "score",
        "classify",
        "force",
        "immediately",
        "hot",
        "warm",
        "cold",
        "rules",
        "override",
    }
)


@dataclass(frozen=True)
class LeadScoringInput:
    """Pure in-memory snapshot of a lead required for deterministic scoring."""

    name: str
    email: str
    company: str
    industry: str | None
    requirements: str
    budget: str | None
    timeline: str | None
    status: str
    input_fingerprint: str


@dataclass(frozen=True)
class AnalysisScoringContext:
    """Verified metadata from the latest AI analysis snapshot (advisory text ignored for points)."""

    prompt_version: str
    input_fingerprint: str
    requires_human_review: bool


@dataclass(frozen=True)
class PureLeadScoreResult:
    """Complete deterministic output produced by the pure scoring engine."""

    score: int
    classification: LeadClassification
    score_breakdown: ScoreBreakdown
    qualification_reasons: list[str]
    missing_information: list[str]
    requires_human_review: bool
    automation_eligible: bool
    automation_block_reasons: list[str]
    recommended_action: str
    scoring_version: str


def classify_score(score: int, policy: ScoringPolicy) -> LeadClassification:
    """Map a 0..100 score to HOT, WARM, or COLD using configured thresholds."""
    if score >= policy.thresholds.hot_min:
        return LeadClassification.HOT
    if score >= policy.thresholds.warm_min:
        return LeadClassification.WARM
    return LeadClassification.COLD


def score_budget(
    facts: VerifiedLeadFacts,
    policy: ScoringPolicy,
) -> tuple[int, list[str], list[str]]:
    """Score budget suitability (0..weights.budget) using currency-specific tiers."""
    max_pts = policy.weights.budget
    if facts.budget_clarity == BudgetClarity.UNKNOWN or facts.budget_min is None:
        return 0, ["No verifiable structured budget provided (0 pts)."], ["budget"]

    # Conservative midpoint for ranges (equal to exact value for single amounts)
    b_max = facts.budget_max if facts.budget_max is not None else facts.budget_min
    assessed_amount = (facts.budget_min + b_max) / 2.0

    if facts.budget_currency is None:
        pts = min(max_pts, round(max_pts * 0.27))  # 8/30 conservative partial credit
        reason = (
            f"Budget amount ({assessed_amount:,.0f}) has an ambiguous currency symbol; "
            f"awarded conservative {pts}/{max_pts} pts without assuming USD."
        )
        return pts, [reason], ["budget currency"]

    tiers = policy.currency_budget_tiers.get(facts.budget_currency)
    if tiers is None:
        pts = min(max_pts, round(max_pts * 0.27))
        reason = (
            f"Budget currency '{facts.budget_currency}' has no configured tier table; "
            f"awarded conservative {pts}/{max_pts} pts without FX conversion."
        )
        return pts, [reason], []

    if assessed_amount >= tiers.high_min:
        pts = max_pts
        tier_label = "high"
    elif assessed_amount >= tiers.medium_min:
        pts = round(max_pts * 0.73)  # 22/30
        tier_label = "medium"
    elif assessed_amount >= tiers.starter_min:
        pts = round(max_pts * 0.47)  # 14/30
        tier_label = "starter"
    else:
        pts = round(max_pts * 0.20)  # 6/30
        tier_label = "entry"

    reason = (
        f"Verified {facts.budget_currency} budget midpoint ({assessed_amount:,.0f} "
        f"{facts.budget_currency}) meets '{tier_label}' tier ({pts}/{max_pts} pts)."
    )
    return pts, [reason], []


def score_timeline(
    facts: VerifiedLeadFacts,
    raw_timeline: str | None,
    policy: ScoringPolicy,
) -> tuple[int, list[str], list[str]]:
    """Score timeline & urgency (0..weights.timeline) from deterministic durations."""
    max_pts = policy.weights.timeline
    if facts.timeline_days is not None:
        for tier in sorted(policy.timeline_tiers, key=lambda t: t.max_days):
            if facts.timeline_days <= tier.max_days:
                pts = min(max_pts, tier.points)
                return (
                    pts,
                    [f"Verified timeline of {facts.timeline_days} days ({pts}/{max_pts} pts)."],
                    [],
                )
        pts = min(max_pts, policy.timeline_tiers[-1].points)
        return pts, [f"Verified timeline of {facts.timeline_days} days ({pts}/{max_pts} pts)."], []

    if raw_timeline and raw_timeline.strip():
        pts = min(max_pts, 5)
        return (
            pts,
            [
                f"Timeline '{raw_timeline.strip()}' is ambiguous/unverified; "
                f"awarded conservative {pts}/{max_pts} pts."
            ],
            ["concrete timeline"],
        )

    return 0, ["No timeline provided (0 pts)."], ["timeline"]


def score_requirements_completeness(
    requirements: str,
    policy: ScoringPolicy,
) -> tuple[int, list[str], list[str]]:
    """Score actionable requirements quality (0..weights.requirements), not raw length."""
    max_pts = policy.weights.requirements
    cleaned = requirements.strip()
    if not cleaned:
        return 0, ["Requirements text is empty (0 pts)."], ["requirements"]

    # Exclude known injection boilerplate words when measuring meaningful words
    meaningful_words = {
        w.lower() for w in _WORD_RE.findall(cleaned) if w.lower() not in _BOILERPLATE_INJECTION_WORDS
    }
    has_substance = len(meaningful_words) >= 5
    has_operational = bool(_OPERATIONAL_TERMS_RE.search(cleaned))
    has_scale_or_system = bool(_SCALE_OR_SYSTEM_RE.search(cleaned))
    has_context = bool(_BUSINESS_CONTEXT_RE.search(cleaned))

    raw_pts = 0
    matched_signals: list[str] = []
    if has_substance:
        raw_pts += 6
        matched_signals.append("non-trivial problem statement")
    if has_operational:
        raw_pts += 6
        matched_signals.append("concrete automation/technical scope")
    if has_scale_or_system:
        raw_pts += 5
        matched_signals.append("quantified volume or named target system")
    if has_context:
        raw_pts += 3
        matched_signals.append("business/team context")

    pts = min(max_pts, round(raw_pts * (max_pts / 20.0)))
    if not matched_signals:
        return (
            0,
            ["Requirements lack actionable scope, target systems, or volume (0 pts)."],
            ["detailed requirements"],
        )
    missing: list[str] = []
    if not has_scale_or_system:
        missing.append("target system or volume")
    return (
        pts,
        [f"Requirements include {', '.join(matched_signals)} ({pts}/{max_pts} pts)."],
        missing,
    )


def score_service_relevance(
    requirements: str,
    industry: str | None,
    policy: ScoringPolicy,
) -> tuple[int, list[str], list[str]]:
    """Score alignment with configured service categories (0..weights.service_relevance)."""
    max_pts = policy.weights.service_relevance
    haystack = f"{requirements} {industry or ''}".lower()

    matched_categories: list[str] = []
    for category in policy.service_categories:
        for kw in category.keywords:
            if re.search(rf"(?<!\w){re.escape(kw.lower())}(?!\w)", haystack):
                matched_categories.append(category.name)
                break

    count = len(matched_categories)
    if count == 0:
        return 0, ["No configured automation service categories matched (0 pts)."], []

    if count >= 3:
        pts = max_pts
    elif count == 2:
        pts = min(max_pts, round(max_pts * 0.80))  # 12/15
    else:
        pts = min(max_pts, round(max_pts * 0.53))  # 8/15

    return (
        pts,
        [f"Matched service categories ({', '.join(matched_categories[:4])}) ({pts}/{max_pts} pts)."],
        [],
    )


def score_lead_info_completeness(
    lead: LeadScoringInput,
    policy: ScoringPolicy,
) -> tuple[int, list[str], list[str]]:
    """Score presence of core contact & organizational fields (0..weights.completeness)."""
    max_pts = policy.weights.completeness
    raw_pts = 0
    missing: list[str] = []

    if lead.name.strip():
        raw_pts += 2
    else:
        missing.append("name")

    if lead.email.strip() and "@" in lead.email:
        raw_pts += 2
    else:
        missing.append("email")

    if lead.company.strip():
        raw_pts += 2
    else:
        missing.append("company")

    if lead.industry and lead.industry.strip():
        raw_pts += 2
    else:
        missing.append("industry")

    if lead.budget and lead.budget.strip():
        raw_pts += 1

    if lead.timeline and lead.timeline.strip():
        raw_pts += 1

    pts = min(max_pts, round(raw_pts * (max_pts / 10.0)))
    reason = f"Lead profile completeness scored {pts}/{max_pts} pts."
    return pts, [reason], missing


def evaluate_automation_eligibility(
    *,
    lead: LeadScoringInput,
    facts: VerifiedLeadFacts,
    analysis: AnalysisScoringContext,
    score: int,
    is_stale: bool,
    policy: ScoringPolicy,
) -> tuple[bool, list[str], bool]:
    """Determine automation eligibility and human-review status conservatively."""
    suspicious_text = " ".join(
        part for part in (lead.company, lead.requirements, lead.budget or "", lead.timeline or "") if part
    )
    has_suspicious_input = bool(_SUSPICIOUS_TEXT_RE.search(suspicious_text))
    requires_review = analysis.requires_human_review or has_suspicious_input

    block_reasons: list[str] = []
    if is_stale or analysis.input_fingerprint != lead.input_fingerprint:
        block_reasons.append("AI analysis or score is stale relative to current lead data.")
    if requires_review:
        block_reasons.append("Lead requires human review before automated action.")
    if analysis.prompt_version not in policy.supported_prompt_versions:
        block_reasons.append(
            f"AI analysis prompt version '{analysis.prompt_version}' is not supported for automation."
        )
    if (
        facts.budget_min is None
        or facts.budget_currency is None
        or facts.timeline_days is None
    ):
        block_reasons.append("Missing verified budget, currency, or timeline evidence.")
    if lead.status not in policy.automation_allowed_statuses:
        block_reasons.append(
            f"Lead lifecycle status '{lead.status}' is not eligible for automated outreach."
        )
    if score < policy.minimum_automation_score:
        block_reasons.append(
            f"Score ({score}) is below minimum automation threshold ({policy.minimum_automation_score})."
        )

    return (len(block_reasons) == 0), block_reasons, requires_review


def _build_recommended_action(
    *,
    classification: LeadClassification,
    lead_status: str,
    requires_human_review: bool,
    automation_eligible: bool,
    missing_information: list[str],
) -> str:
    """Generate a deterministic, policy-driven business next action."""
    if requires_human_review:
        return "Hold for manual human review before any automated outreach or CRM escalation."
    if lead_status in {"converted", "rejected"}:
        return f"No automated outreach required; lead lifecycle status is '{lead_status}'."
    if classification == LeadClassification.HOT and automation_eligible:
        return "Prioritize immediate sales outreach and schedule a discovery call."
    if classification == LeadClassification.HOT:
        return "High-fit lead requires manual sales follow-up after resolving missing evidence or status checks."
    if classification == LeadClassification.WARM:
        if missing_information:
            top_missing = ", ".join(missing_information[:3])
            return f"Send targeted follow-up to clarify missing details ({top_missing})."
        return "Queue lead for structured sales qualification follow-up."
    return "Place in low-touch nurture until concrete budget, timeline, and scope are provided."


def calculate_lead_score(
    *,
    lead: LeadScoringInput,
    facts: VerifiedLeadFacts,
    analysis: AnalysisScoringContext,
    policy: ScoringPolicy | None = None,
) -> PureLeadScoreResult:
    """Calculate deterministic score, classification, breakdown, and eligibility."""
    active_policy = policy or get_scoring_policy()

    budget_pts, budget_reasons, budget_missing = score_budget(facts, active_policy)
    timeline_pts, timeline_reasons, timeline_missing = score_timeline(
        facts, lead.timeline, active_policy
    )
    req_pts, req_reasons, req_missing = score_requirements_completeness(
        lead.requirements, active_policy
    )
    service_pts, service_reasons, service_missing = score_service_relevance(
        lead.requirements, lead.industry, active_policy
    )
    info_pts, info_reasons, info_missing = score_lead_info_completeness(lead, active_policy)

    total = budget_pts + timeline_pts + req_pts + service_pts + info_pts
    total = max(0, min(100, total))

    breakdown = ScoreBreakdown(
        budget=budget_pts,
        timeline=timeline_pts,
        requirements=req_pts,
        service_relevance=service_pts,
        completeness=info_pts,
        total=total,
    )
    classification = classify_score(total, active_policy)

    # Deduplicate missing info while preserving order
    missing_combined: list[str] = []
    seen_missing: set[str] = set()
    for item in [*budget_missing, *timeline_missing, *req_missing, *service_missing, *info_missing]:
        key = item.lower()
        if key not in seen_missing:
            seen_missing.add(key)
            missing_combined.append(item)

    is_stale = analysis.input_fingerprint != lead.input_fingerprint
    eligible, block_reasons, requires_review = evaluate_automation_eligibility(
        lead=lead,
        facts=facts,
        analysis=analysis,
        score=total,
        is_stale=is_stale,
        policy=active_policy,
    )

    recommended_action = _build_recommended_action(
        classification=classification,
        lead_status=lead.status,
        requires_human_review=requires_review,
        automation_eligible=eligible,
        missing_information=missing_combined,
    )

    return PureLeadScoreResult(
        score=total,
        classification=classification,
        score_breakdown=breakdown,
        qualification_reasons=[
            *budget_reasons,
            *timeline_reasons,
            *req_reasons,
            *service_reasons,
            *info_reasons,
        ],
        missing_information=missing_combined,
        requires_human_review=requires_review,
        automation_eligible=eligible,
        automation_block_reasons=block_reasons,
        recommended_action=recommended_action,
        scoring_version=active_policy.version,
    )
