"""Deterministic template-based explanations and required actions (T10-C).

Translates immutable T10-B ``Decision`` outputs into human-readable templates,
structured coverage summaries, notices, and deduplicated ``RequiredAction`` values
without altering, upgrading, or re-evaluating any rights decision.

Imports only ``app.rights_engine``, ``dataclasses``, and ``typing``. Contains no
database, network, filesystem, clock, or LLM code, and produces no legal advice or
fabricated quotes/page numbers. Date fields on explanation DTOs use ISO-8601
``YYYY-MM-DD`` strings so this module requires no direct ``datetime`` import.
"""

from dataclasses import dataclass
from typing import Literal

from app.rights_engine.evaluate import (
    AtomState,
    AtomTrace,
    Decision,
    EditCheckResult,
    Outcome,
    ReasonCode,
)
from app.rights_engine.matching import UsageRequest
from app.rights_engine.types import EditType

RequiredAction = Literal[
    "REQUEST_EXTENSION",
    "OBTAIN_APPROVAL",
    "RECORD_ANCHOR_DATE",
    "REVIEW_DOCUMENT",
    "RESOLVE_CONFLICT",
    "CONFIRM_PLATFORM_AUTHORISATION",
]

PLATFORM_AUTHORISATION_NOTICE: str = (
    "Confirm platform authorisation. Platform permission does not extend "
    "contractual rights and is not tracked in the MVP."
)

_ACTION_ORDER: tuple[RequiredAction, ...] = (
    "REVIEW_DOCUMENT",
    "RECORD_ANCHOR_DATE",
    "RESOLVE_CONFLICT",
    "OBTAIN_APPROVAL",
    "REQUEST_EXTENSION",
    "CONFIRM_PLATFORM_AUTHORISATION",
)

_OUTCOME_HEADLINES: dict[Outcome, str] = {
    "PERMITTED_UNDER_RECORDED_TERMS": (
        "Permitted under recorded terms for the requested scope and dates."
    ),
    "NOT_PERMITTED": "Not permitted under recorded terms.",
    "REQUIRES_REVIEW": "Requires human review before proceeding.",
    "EXPIRED": "Recorded rights have expired before the end of the requested dates.",
}

_REASON_SPECS: dict[ReasonCode, tuple[str, RequiredAction | None]] = {
    "NO_LINKED_AGREEMENT": (
        "No agreement is linked to this asset, so rights cannot be evaluated.",
        None,
    ),
    "NO_PUBLISHED_RIGHTS": (
        "A linked agreement has no published, human-confirmed rights version.",
        "REVIEW_DOCUMENT",
    ),
    "UNREVIEWED_DOCUMENT": (
        "A linked agreement has an unreviewed document not included in its latest rights version.",
        "REVIEW_DOCUMENT",
    ),
    "CATEGORY_UNCLEAR": (
        "A gating contract category is marked unclear and requires human review.",
        "REVIEW_DOCUMENT",
    ),
    "CONFLICTING_TERMS": (
        "Recorded terms conflict or disagree for this scope; no automatic winner is chosen.",
        "RESOLVE_CONFLICT",
    ),
    "EXPLICIT_PROHIBITION": (
        "A confirmed prohibition bars the requested use or edit.",
        None,
    ),
    "UNCLEAR_TERM": (
        "Relevant term wording, scope, or effective boundary is unstated or unclear.",
        "REVIEW_DOCUMENT",
    ),
    "ANCHOR_DATE_MISSING": (
        "A required anchor date is missing, so the term window cannot be resolved.",
        "RECORD_ANCHOR_DATE",
    ),
    "PRECONDITION_UNMET": (
        "A required precondition or matching approval is missing, expired, or revoked.",
        "OBTAIN_APPROVAL",
    ),
    "OWNERSHIP_REVIEW": (
        "Ownership is assigned to the brand, joint, or unclear with no covering grant.",
        "REVIEW_DOCUMENT",
    ),
    "LICENCE_ENDED": (
        "A matching grant ended before this date segment.",
        "REQUEST_EXTENSION",
    ),
    "AGREEMENT_TERMINATED": (
        "The agreement was confirmed terminated before or on this date segment.",
        "REQUEST_EXTENSION",
    ),
    "BRAND_NOT_LICENSED": (
        "No matching grant covers the requested advertiser brand.",
        "REQUEST_EXTENSION",
    ),
    "USAGE_TYPE_NOT_GRANTED": (
        "No matching grant covers the requested usage type.",
        "REQUEST_EXTENSION",
    ),
    "CHANNEL_NOT_GRANTED": (
        "No matching grant covers the requested channel.",
        "REQUEST_EXTENSION",
    ),
    "TERRITORY_NOT_GRANTED": (
        "No matching grant covers the requested territory.",
        "REQUEST_EXTENSION",
    ),
    "NOT_YET_ACTIVE": (
        "Matching grants only begin after the requested date segment.",
        None,
    ),
    "NO_GRANT_FOR_DATES": (
        "No active grant covers the requested dates.",
        "REQUEST_EXTENSION",
    ),
    "EDIT_NOT_GRANTED": (
        "No confirmed editing permission covers this edit within an overlapping usage grant.",
        "REQUEST_EXTENSION",
    ),
}

_EDIT_STATE_MESSAGES: dict[AtomState, str] = {
    "ALLOW": "Editing is permitted under recorded terms for this segment.",
    "DENY": "Editing is explicitly prohibited for this segment.",
    "CONFLICT": "Editing terms conflict for this segment and require review.",
    "UNKNOWN": "Editing status is unclear or unresolved for this segment.",
    "CONDITIONAL": "Editing requires unmet conditions to be fulfilled.",
    "EXPIRED": "Editing rights expired before this segment.",
    "NONE": "No confirmed editing permission covers this segment.",
}


@dataclass(frozen=True, slots=True)
class ReasonExplanation:
    """Deterministic explanation for a single evaluator reason code."""

    code: ReasonCode
    message: str
    is_primary: bool
    action: RequiredAction | None


@dataclass(frozen=True, slots=True)
class CoverageSummary:
    """Structured per-atom usage coverage retaining opaque provenance identifiers."""

    territory: str
    start: str
    end: str
    state: AtomState
    reason_codes: tuple[ReasonCode, ...]
    term_ids: tuple[str, ...]
    agreement_ids: tuple[str, ...]
    rights_version_ids: tuple[str, ...]
    evidence_refs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class EditExplanation:
    """Structured per-(edit, segment) explanation separate from usage coverage."""

    edit: EditType
    start: str
    end: str
    state: AtomState
    reason_codes: tuple[ReasonCode, ...]
    message: str
    term_ids: tuple[str, ...]
    inherited_grant_ids: tuple[str, ...]
    evidence_refs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Explanation:
    """Immutable explanation rendered from a T10-B ``Decision`` and ``UsageRequest``."""

    outcome: Outcome
    headline: str
    summary: str
    reason_explanations: tuple[ReasonExplanation, ...]
    required_actions: tuple[RequiredAction, ...]
    notices: tuple[str, ...]
    coverage: tuple[CoverageSummary, ...]
    edit_explanations: tuple[EditExplanation, ...]
    covered_until: str | None
    rights_version_ids: tuple[str, ...]
    inputs_hash: str
    engine_version: str


def _lookup_reason(code: ReasonCode) -> tuple[str, RequiredAction | None]:
    spec = _REASON_SPECS.get(code)
    if spec is None:
        raise ValueError(f"Unknown reason code: {code!r}.")
    return spec


def _primary_reason_codes(decision: Decision) -> set[ReasonCode]:
    """Identify primary reason codes using evaluator-provided states (no re-evaluation)."""
    if not decision.atoms and not decision.edit_checks:
        return set(decision.reason_codes)

    all_states = [a.state for a in decision.atoms] + [e.state for e in decision.edit_checks]
    primary_states: set[AtomState]
    if any(s == "DENY" for s in all_states):
        primary_states = {"DENY"}
    elif any(s in ("CONFLICT", "UNKNOWN", "CONDITIONAL") for s in all_states):
        primary_states = {"CONFLICT", "UNKNOWN", "CONDITIONAL"}
    elif any(s == "NONE" for s in all_states):
        primary_states = {"NONE"}
    elif any(s == "EXPIRED" for s in all_states):
        primary_states = {"EXPIRED"}
    else:
        primary_states = set()

    primary: set[ReasonCode] = set()
    for atom in decision.atoms:
        if atom.state in primary_states:
            primary.update(atom.reason_codes)
    for edit in decision.edit_checks:
        if edit.state in primary_states:
            primary.update(edit.reason_codes)

    # Approved Decision #3: AGREEMENT_TERMINATED is primary when both expiry codes apply.
    if "AGREEMENT_TERMINATED" in primary and "LICENCE_ENDED" in primary:
        primary.discard("LICENCE_ENDED")
    return primary


def _build_coverage_summary(atom: AtomTrace) -> CoverageSummary:
    term_ids = tuple(sorted({p.term_id for p in atom.provenance}))
    agreement_ids = tuple(sorted({p.agreement_id for p in atom.provenance}))
    rv_ids = tuple(sorted({p.rights_version_id for p in atom.provenance}))
    seen_ev: set[str] = set()
    ordered_ev: list[str] = []
    for prov in atom.provenance:
        for ref in prov.evidence_refs:
            if ref not in seen_ev:
                seen_ev.add(ref)
                ordered_ev.append(ref)
    return CoverageSummary(
        territory=atom.territory,
        start=atom.start.isoformat(),
        end=atom.end.isoformat(),
        state=atom.state,
        reason_codes=atom.reason_codes,
        term_ids=term_ids,
        agreement_ids=agreement_ids,
        rights_version_ids=rv_ids,
        evidence_refs=tuple(ordered_ev),
    )


def _build_edit_explanation(edit: EditCheckResult) -> EditExplanation:
    term_ids = tuple(sorted({p.term_id for p in edit.provenance}))
    seen_ev: set[str] = set()
    ordered_ev: list[str] = []
    for prov in edit.provenance:
        for ref in prov.evidence_refs:
            if ref not in seen_ev:
                seen_ev.add(ref)
                ordered_ev.append(ref)
    if edit.reason_codes:
        parts = [_lookup_reason(code)[0] for code in edit.reason_codes]
        message = " ".join(parts)
    else:
        message = _EDIT_STATE_MESSAGES[edit.state]
    return EditExplanation(
        edit=edit.edit,
        start=edit.start.isoformat(),
        end=edit.end.isoformat(),
        state=edit.state,
        reason_codes=edit.reason_codes,
        message=message,
        term_ids=term_ids,
        inherited_grant_ids=edit.inherited_grant_ids,
        evidence_refs=tuple(ordered_ev),
    )


def _build_summary(
    decision: Decision,
    headline: str,
    covered_until_iso: str | None,
) -> str:
    parts = [headline]
    if decision.outcome != "PERMITTED_UNDER_RECORDED_TERMS":
        if covered_until_iso is not None:
            parts.append(
                f"Usage coverage is uninterrupted through {covered_until_iso} across all "
                "requested territories; this does not make the overall request permitted."
            )
        elif decision.atoms:
            parts.append(
                "No uninterrupted prefix of the request is covered across all requested "
                "territories."
            )
    if decision.edit_checks and any(ec.state != "ALLOW" for ec in decision.edit_checks):
        parts.append(
            "One or more requested edits are not permitted or require review; editing "
            "results are tracked separately from usage-date coverage."
        )
    parts.append("Based on recorded terms only; this is not legal advice.")
    return " ".join(parts)


def explain(decision: Decision, request: UsageRequest) -> Explanation:
    """Render a deterministic ``Explanation`` from ``decision`` and ``request``."""
    headline = _OUTCOME_HEADLINES.get(decision.outcome)
    if headline is None:
        raise ValueError(f"Unknown decision outcome: {decision.outcome!r}.")

    primary_codes = _primary_reason_codes(decision)
    reason_items: list[ReasonExplanation] = []
    actions_found: set[RequiredAction] = set()

    for code in decision.reason_codes:
        message, action = _lookup_reason(code)
        if action is not None:
            actions_found.add(action)
        reason_items.append(
            ReasonExplanation(
                code=code,
                message=message,
                is_primary=code in primary_codes,
                action=action,
            )
        )

    reason_items.sort(key=lambda item: (0 if item.is_primary else 1, item.code))

    notices: list[str] = []
    if request.usage_type == "whitelisted":
        notices.append(PLATFORM_AUTHORISATION_NOTICE)
        actions_found.add("CONFIRM_PLATFORM_AUTHORISATION")

    ordered_actions = tuple(act for act in _ACTION_ORDER if act in actions_found)
    coverage = tuple(_build_coverage_summary(atom) for atom in decision.atoms)
    edit_explanations = tuple(_build_edit_explanation(ec) for ec in decision.edit_checks)
    covered_until_iso = (
        decision.covered_until.isoformat() if decision.covered_until is not None else None
    )

    return Explanation(
        outcome=decision.outcome,
        headline=headline,
        summary=_build_summary(decision, headline, covered_until_iso),
        reason_explanations=tuple(reason_items),
        required_actions=ordered_actions,
        notices=tuple(notices),
        coverage=coverage,
        edit_explanations=edit_explanations,
        covered_until=covered_until_iso,
        rights_version_ids=decision.rights_version_ids,
        inputs_hash=decision.inputs_hash,
        engine_version=decision.engine_version,
    )
