"""Pure evaluation contracts, relation validation, and dimension matching (T10-A).

This module imports only Python standard-library modules, ``app.rights_engine.types``,
``app.rights_engine.territories``, and ``app.rights_engine.dates``. It contains no
database, network, filesystem, environment, clock, or LLM code, and implements no
Step 1 gates, Step 5 state rules, Step 6 aggregation, or explanation templates
(those belong to T10-B and T10-C).

Canonicalization rules for ``inputs_hash`` (SHA-256 over compact ASCII JSON):
- Unordered collections are sorted canonically: ``request.territories`` (country
  codes; ``"WORLDWIDE"`` stays the literal string), ``request.edits``,
  ``context.agreements`` (by ``agreement_id``), ``agreement.category_states``
  (by category), ``agreement.terms`` (by ``term_id``), ``agreement.relations``
  (by ``relation_id``), and ``context.approvals`` (by ``approval_id``).
- Semantically ordered sequences preserve their exact input order, including
  ``term_record.evidence_refs`` and list fields inside term payloads.
- Reference table versions (``ISO_3166_1_ALPHA_2_VERSION``, ``REGION_TABLE_VERSION``)
  are included so table updates always change the hash.
- No Python ``hash()``, timestamps, clocks, or random values are used.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal

from app.rights_engine.dates import (
    AnchorDates,
    EmptyWindow,
    ReplacementSpec,
    ResolvedDate,
    ResolvedWindow,
    TerminationSpec,
    TermWindow,
    UnresolvedDate,
    UnresolvedWindow,
    apply_replacement,
    apply_termination,
    resolve_window,
)
from app.rights_engine.territories import (
    ISO_3166_1_ALPHA_2_CODES,
    ISO_3166_1_ALPHA_2_VERSION,
    REGION_TABLE_VERSION,
    normalize_territory_code,
    normalize_territory_codes,
    resolve_territory_set,
)
from app.rights_engine.types import (
    ApprovalTerm,
    Channel,
    Channels,
    EditingTerm,
    EditType,
    EditTypes,
    ExclusivityTerm,
    ExtensionOptionTerm,
    OwnershipTerm,
    Scope,
    Term,
    TerminationTerm,
    Territory,
    Text,
    UsageTerm,
    UsageType,
    UsageTypes,
)

MatchKind = Literal["clear_match", "possible_match", "cannot_match"]
RelationKind = Literal["replaces", "exception_to", "contradicts"]
CategoryState = Literal["present", "confirmed_absent", "unclear"]
ApprovalStatus = Literal["met", "revoked"]
UncertaintyDimension = Literal[
    "usage_type",
    "channel",
    "territory",
    "window",
    "approver",
    "method",
    "edit_type",
    "replacement",
    "termination",
    "exception",
]
DimensionName = Literal[
    "usage_type",
    "channel",
    "territory",
    "window",
    "approver",
    "method",
    "edit_type",
]

_VALID_USAGE_TYPES = ("organic", "paid", "whitelisted")
_VALID_CHANNELS = ("instagram", "facebook", "tiktok", "youtube", "website", "other")
_VALID_EDIT_TYPES = ("crop", "caption", "cutdown", "audio", "ai_modify")
_VALID_RELATION_KINDS = ("replaces", "exception_to", "contradicts")
_VALID_CATEGORIES = (
    "usage",
    "editing",
    "approval",
    "exclusivity",
    "ownership",
    "extension_option",
    "termination",
)
_VALID_CATEGORY_STATES = ("present", "confirmed_absent", "unclear")
_VALID_APPROVAL_STATUSES = ("met", "revoked")
_TERM_CLASSES = (
    UsageTerm,
    EditingTerm,
    ApprovalTerm,
    ExclusivityTerm,
    OwnershipTerm,
    ExtensionOptionTerm,
    TerminationTerm,
)


class RelationValidationError(ValueError):
    """Raised when term relations violate structural or semantic invariants."""


def _require_non_blank_str(value: object, *, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-blank string.")
    return value


def _require_calendar_date(value: object, *, field_name: str) -> date:
    if isinstance(value, datetime) or not isinstance(value, date):
        raise ValueError(f"{field_name} must be a calendar date (not {type(value).__name__}).")
    return value


@dataclass(frozen=True, slots=True)
class UsageRequest:
    """Immutable proposed-use request evaluated against linked agreements."""

    brand_id: str
    usage_type: UsageType
    channel: Channel
    territories: tuple[str, ...] | Literal["WORLDWIDE"]
    start: date
    end: date
    edits: tuple[EditType, ...] = ()

    def __post_init__(self) -> None:
        _require_non_blank_str(self.brand_id, field_name="brand_id")
        if self.usage_type not in _VALID_USAGE_TYPES:
            raise ValueError(f"Invalid usage_type: {self.usage_type!r}.")
        if self.channel not in _VALID_CHANNELS:
            raise ValueError(f"Invalid channel: {self.channel!r}.")

        if self.territories != "WORLDWIDE":
            if not isinstance(self.territories, tuple):
                raise ValueError("territories must be 'WORLDWIDE' or a tuple of ISO alpha-2 codes.")
            if not self.territories:
                raise ValueError("territories must contain at least one ISO alpha-2 code.")
            normalized = normalize_territory_codes(self.territories)
            for code in normalized:
                if code not in ISO_3166_1_ALPHA_2_CODES:
                    raise ValueError(
                        f"UsageRequest territory must be an ISO alpha-2 code, not {code!r}."
                    )
            object.__setattr__(self, "territories", normalized)

        _require_calendar_date(self.start, field_name="start")
        _require_calendar_date(self.end, field_name="end")
        if self.end < self.start:
            raise ValueError("UsageRequest.end must not precede UsageRequest.start.")

        if not isinstance(self.edits, tuple):
            raise ValueError("edits must be a tuple of EditType values.")
        seen_edits: set[EditType] = set()
        for edit in self.edits:
            if edit not in _VALID_EDIT_TYPES:
                raise ValueError(f"Invalid edit type: {edit!r}.")
            if edit in seen_edits:
                raise ValueError(f"Duplicate edit type: {edit!r}.")
            seen_edits.add(edit)

    def expanded_territories(self) -> tuple[str, ...]:
        """Return canonical sorted ISO alpha-2 codes covered by this request."""
        if self.territories == "WORLDWIDE":
            return tuple(sorted(ISO_3166_1_ALPHA_2_CODES))
        return tuple(sorted(self.territories))


@dataclass(frozen=True, slots=True)
class TermRecord:
    """Published term plus opaque identifiers, hash, and ordered evidence references."""

    term_id: str
    term_key: str
    agreement_id: str
    rights_version_id: str
    payload_hash: str
    term: Term
    evidence_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_non_blank_str(self.term_id, field_name="term_id")
        _require_non_blank_str(self.term_key, field_name="term_key")
        _require_non_blank_str(self.agreement_id, field_name="agreement_id")
        _require_non_blank_str(self.rights_version_id, field_name="rights_version_id")
        _require_non_blank_str(self.payload_hash, field_name="payload_hash")
        if not isinstance(self.term, _TERM_CLASSES):
            raise ValueError(
                f"term must be a validated T09-B Term, not {type(self.term).__name__}."
            )
        if not isinstance(self.evidence_refs, tuple):
            raise ValueError("evidence_refs must be a tuple of non-blank strings.")
        for ref in self.evidence_refs:
            _require_non_blank_str(ref, field_name="evidence_refs item")


@dataclass(frozen=True, slots=True)
class RelationRecord:
    """Reviewer-recorded relation between two terms in the same agreement version."""

    relation_id: str
    agreement_id: str
    rights_version_id: str
    relation: RelationKind
    from_term_id: str
    to_term_id: str
    effective_from: ResolvedDate | UnresolvedDate | None = None

    def __post_init__(self) -> None:
        _require_non_blank_str(self.relation_id, field_name="relation_id")
        _require_non_blank_str(self.agreement_id, field_name="agreement_id")
        _require_non_blank_str(self.rights_version_id, field_name="rights_version_id")
        if self.relation not in _VALID_RELATION_KINDS:
            raise RelationValidationError(f"Invalid relation kind: {self.relation!r}.")
        _require_non_blank_str(self.from_term_id, field_name="from_term_id")
        _require_non_blank_str(self.to_term_id, field_name="to_term_id")
        if self.effective_from is not None:
            if not isinstance(self.effective_from, (ResolvedDate, UnresolvedDate)):
                raise RelationValidationError(
                    "effective_from must be ResolvedDate, UnresolvedDate, or None."
                )
            if self.relation != "replaces":
                raise RelationValidationError(
                    f"effective_from is only valid for 'replaces' relations, not {self.relation!r}."
                )


@dataclass(frozen=True, slots=True)
class ApprovalRecord:
    """Append-only fulfilment/revocation input contract tied to exact term_key + payload_hash."""

    approval_id: str
    term_key: str
    payload_hash: str
    status: ApprovalStatus
    valid_from: date
    valid_to: date

    def __post_init__(self) -> None:
        _require_non_blank_str(self.approval_id, field_name="approval_id")
        _require_non_blank_str(self.term_key, field_name="term_key")
        _require_non_blank_str(self.payload_hash, field_name="payload_hash")
        if self.status not in _VALID_APPROVAL_STATUSES:
            raise ValueError(f"Invalid approval status: {self.status!r}.")
        _require_calendar_date(self.valid_from, field_name="valid_from")
        _require_calendar_date(self.valid_to, field_name="valid_to")
        if self.valid_to < self.valid_from:
            raise ValueError("ApprovalRecord.valid_to must not precede valid_from.")


def _term_effect(term: Term) -> str | None:
    if isinstance(term, (UsageTerm, EditingTerm)):
        return term.effect
    return None


def validate_relations(
    terms: tuple[TermRecord, ...],
    relations: tuple[RelationRecord, ...],
    *,
    agreement_id: str | None = None,
    rights_version_id: str | None = None,
) -> None:
    """Validate relation endpoints, agreement scoping, opposite effects, and acyclicity."""
    term_by_id: dict[str, TermRecord] = {}
    for record in terms:
        if record.term_id in term_by_id:
            raise RelationValidationError(f"Duplicate term_id: {record.term_id!r}.")
        term_by_id[record.term_id] = record

    seen_relation_ids: set[str] = set()
    adjacency: dict[str, list[str]] = {}

    for rel in relations:
        if rel.relation_id in seen_relation_ids:
            raise RelationValidationError(f"Duplicate relation_id: {rel.relation_id!r}.")
        seen_relation_ids.add(rel.relation_id)

        if agreement_id is not None and rel.agreement_id != agreement_id:
            raise RelationValidationError(
                f"Relation {rel.relation_id!r} belongs to agreement {rel.agreement_id!r}, "
                f"expected {agreement_id!r}."
            )
        if rights_version_id is not None and rel.rights_version_id != rights_version_id:
            raise RelationValidationError(
                f"Relation {rel.relation_id!r} belongs to rights version "
                f"{rel.rights_version_id!r}, expected {rights_version_id!r}."
            )
        if rel.from_term_id == rel.to_term_id:
            raise RelationValidationError(
                f"Self-loop relation {rel.relation_id!r} on term {rel.from_term_id!r} is forbidden."
            )

        from_term = term_by_id.get(rel.from_term_id)
        if from_term is None:
            raise RelationValidationError(
                f"Relation {rel.relation_id!r} references missing from_term_id "
                f"{rel.from_term_id!r}."
            )
        to_term = term_by_id.get(rel.to_term_id)
        if to_term is None:
            raise RelationValidationError(
                f"Relation {rel.relation_id!r} references missing to_term_id {rel.to_term_id!r}."
            )

        if from_term.agreement_id != rel.agreement_id or to_term.agreement_id != rel.agreement_id:
            raise RelationValidationError(
                f"Cross-agreement relation {rel.relation_id!r} is forbidden."
            )
        if (
            from_term.rights_version_id != rel.rights_version_id
            or to_term.rights_version_id != rel.rights_version_id
        ):
            raise RelationValidationError(
                f"Relation {rel.relation_id!r} spans different rights versions."
            )

        if rel.relation == "exception_to":
            if from_term.term.category != to_term.term.category:
                raise RelationValidationError(
                    f"exception_to relation {rel.relation_id!r} must link terms in the same "
                    "category."
                )
            from_effect = _term_effect(from_term.term)
            to_effect = _term_effect(to_term.term)
            if from_effect is None or to_effect is None or from_effect == to_effect:
                raise RelationValidationError(
                    f"exception_to relation {rel.relation_id!r} must link terms with opposite "
                    "effects."
                )

        adjacency.setdefault(rel.from_term_id, []).append(rel.to_term_id)

    # 3-color DFS detects any directed cycle within relations (0=unvisited, 1=visiting, 2=done).
    state: dict[str, int] = {}
    for start_node in sorted(adjacency):
        if state.get(start_node, 0) != 0:
            continue
        stack: list[tuple[str, int]] = [(start_node, 0)]
        state[start_node] = 1
        while stack:
            node, idx = stack[-1]
            neighbors = adjacency.get(node, [])
            if idx >= len(neighbors):
                state[node] = 2
                stack.pop()
                continue
            stack[-1] = (node, idx + 1)
            nxt = neighbors[idx]
            nxt_state = state.get(nxt, 0)
            if nxt_state == 1:
                raise RelationValidationError(f"Cycle detected in relations involving {nxt!r}.")
            if nxt_state == 0:
                state[nxt] = 1
                stack.append((nxt, 0))


@dataclass(frozen=True, slots=True)
class AgreementInput:
    """Immutable agreement snapshot passed to the pure rights engine."""

    agreement_id: str
    brand_id: str
    rights_version_id: str | None = None
    has_unreviewed_document: bool = False
    anchors: AnchorDates = AnchorDates()
    termination: TerminationSpec = TerminationSpec(state="not_terminated")
    category_states: tuple[tuple[str, CategoryState], ...] = ()
    terms: tuple[TermRecord, ...] = ()
    relations: tuple[RelationRecord, ...] = ()

    def __post_init__(self) -> None:
        _require_non_blank_str(self.agreement_id, field_name="agreement_id")
        _require_non_blank_str(self.brand_id, field_name="brand_id")
        if self.rights_version_id is not None:
            _require_non_blank_str(self.rights_version_id, field_name="rights_version_id")
        if not isinstance(self.has_unreviewed_document, bool):
            raise ValueError("has_unreviewed_document must be a bool.")
        if not isinstance(self.anchors, AnchorDates):
            raise ValueError("anchors must be an AnchorDates instance.")
        if not isinstance(self.termination, TerminationSpec):
            raise ValueError("termination must be a TerminationSpec instance.")

        if not isinstance(self.category_states, tuple):
            raise ValueError("category_states must be a tuple of (category, state) pairs.")
        seen_cats: set[str] = set()
        for pair in self.category_states:
            if not isinstance(pair, tuple) or len(pair) != 2:
                raise ValueError("Each category_states entry must be a (category, state) 2-tuple.")
            cat, cat_state = pair
            if cat not in _VALID_CATEGORIES:
                raise ValueError(f"Invalid category in category_states: {cat!r}.")
            if cat_state not in _VALID_CATEGORY_STATES:
                raise ValueError(f"Invalid category state: {cat_state!r}.")
            if cat in seen_cats:
                raise ValueError(f"Duplicate category in category_states: {cat!r}.")
            seen_cats.add(cat)

        if not isinstance(self.terms, tuple):
            raise ValueError("terms must be a tuple of TermRecord instances.")
        if not isinstance(self.relations, tuple):
            raise ValueError("relations must be a tuple of RelationRecord instances.")

        if self.rights_version_id is None and (self.terms or self.relations):
            raise ValueError("terms and relations require a published rights_version_id.")

        seen_term_ids: set[str] = set()
        seen_term_keys: set[str] = set()
        for record in self.terms:
            if not isinstance(record, TermRecord):
                raise ValueError("Each terms item must be a TermRecord.")
            if record.agreement_id != self.agreement_id:
                raise ValueError(
                    f"Term {record.term_id!r} belongs to agreement {record.agreement_id!r}, "
                    f"expected {self.agreement_id!r}."
                )
            if record.rights_version_id != self.rights_version_id:
                raise ValueError(
                    f"Term {record.term_id!r} belongs to rights version "
                    f"{record.rights_version_id!r}, expected {self.rights_version_id!r}."
                )
            if record.term_id in seen_term_ids:
                raise ValueError(f"Duplicate term_id in agreement: {record.term_id!r}.")
            if record.term_key in seen_term_keys:
                raise ValueError(f"Duplicate term_key in agreement: {record.term_key!r}.")
            seen_term_ids.add(record.term_id)
            seen_term_keys.add(record.term_key)

        for rel in self.relations:
            if not isinstance(rel, RelationRecord):
                raise RelationValidationError("Each relations item must be a RelationRecord.")

        validate_relations(
            self.terms,
            self.relations,
            agreement_id=self.agreement_id,
            rights_version_id=self.rights_version_id,
        )


@dataclass(frozen=True, slots=True)
class EvaluationContext:
    """Complete immutable input context for deterministic evaluation."""

    agreements: tuple[AgreementInput, ...] = ()
    approvals: tuple[ApprovalRecord, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.agreements, tuple):
            raise ValueError("agreements must be a tuple of AgreementInput instances.")
        if not isinstance(self.approvals, tuple):
            raise ValueError("approvals must be a tuple of ApprovalRecord instances.")

        seen_agreements: set[str] = set()
        seen_terms: set[str] = set()
        seen_relations: set[str] = set()
        for agreement in self.agreements:
            if not isinstance(agreement, AgreementInput):
                raise ValueError("Each agreements item must be an AgreementInput.")
            if agreement.agreement_id in seen_agreements:
                raise ValueError(f"Duplicate agreement_id: {agreement.agreement_id!r}.")
            seen_agreements.add(agreement.agreement_id)
            for term in agreement.terms:
                if term.term_id in seen_terms:
                    raise ValueError(f"Duplicate global term_id: {term.term_id!r}.")
                seen_terms.add(term.term_id)
            for rel in agreement.relations:
                if rel.relation_id in seen_relations:
                    raise RelationValidationError(
                        f"Duplicate global relation_id: {rel.relation_id!r}."
                    )
                seen_relations.add(rel.relation_id)

        seen_approvals: set[str] = set()
        for approval in self.approvals:
            if not isinstance(approval, ApprovalRecord):
                raise ValueError("Each approvals item must be an ApprovalRecord.")
            if approval.approval_id in seen_approvals:
                raise ValueError(f"Duplicate approval_id: {approval.approval_id!r}.")
            seen_approvals.add(approval.approval_id)


@dataclass(frozen=True, slots=True)
class UsageAtom:
    """One territory over one inclusive calendar-date segment."""

    territory: str
    start: date
    end: date
    usage_type: UsageType
    channel: Channel

    def __post_init__(self) -> None:
        canonical = normalize_territory_code(self.territory)
        if canonical not in ISO_3166_1_ALPHA_2_CODES:
            raise ValueError(f"UsageAtom territory must be an ISO alpha-2 code, not {canonical!r}.")
        object.__setattr__(self, "territory", canonical)
        _require_calendar_date(self.start, field_name="start")
        _require_calendar_date(self.end, field_name="end")
        if self.end < self.start:
            raise ValueError("UsageAtom.end must not precede UsageAtom.start.")
        if self.usage_type not in _VALID_USAGE_TYPES:
            raise ValueError(f"Invalid usage_type: {self.usage_type!r}.")
        if self.channel not in _VALID_CHANNELS:
            raise ValueError(f"Invalid channel: {self.channel!r}.")


@dataclass(frozen=True, slots=True)
class DimensionMatch:
    """Deterministic match outcome for a single contract dimension."""

    dimension: DimensionName
    match: MatchKind
    reason: str


@dataclass(frozen=True, slots=True)
class ReplacementOutcome:
    """Preserved replacement relation identity and effective-boundary uncertainty."""

    relation_id: str
    from_term_id: str
    to_term_id: str
    effective_from: ResolvedDate | UnresolvedDate
    is_unresolved: bool


@dataclass(frozen=True, slots=True)
class ResolvedTermWindowState:
    """Resolved effective window for one term plus replacement/termination uncertainty."""

    window: TermWindow
    replacements: tuple[ReplacementOutcome, ...] = ()
    relation_ids: tuple[str, ...] = ()
    relation_kinds: tuple[RelationKind, ...] = ()
    uncertain_dimensions: tuple[UncertaintyDimension, ...] = ()
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TermMatchResult:
    """Structured per-term match result retaining full provenance for T10-B/T10-C."""

    term_id: str
    term_key: str
    agreement_id: str
    rights_version_id: str
    payload_hash: str
    category: str
    effect: str | None
    match: MatchKind
    evidence_refs: tuple[str, ...]
    dimension_matches: tuple[DimensionMatch, ...]
    reasons: tuple[str, ...]
    uncertain_dimensions: tuple[UncertaintyDimension, ...]
    effective_window: TermWindow | None
    relation_ids: tuple[str, ...]
    relation_kinds: tuple[RelationKind, ...]
    suppressed_by_exception_ids: tuple[str, ...]
    uncertain_exception_ids: tuple[str, ...]
    brand_in_scope: bool


@dataclass(frozen=True, slots=True)
class ContradictionPairMatch:
    """Preserved classifications for both sides of a ``contradicts`` relation."""

    relation_id: str
    agreement_id: str
    rights_version_id: str
    from_term_match: TermMatchResult
    to_term_match: TermMatchResult
    is_conflict: bool


@dataclass(frozen=True, slots=True)
class AtomMatchResult:
    """All term, relation, replacement, and contradiction matches for one ``UsageAtom``."""

    atom: UsageAtom
    usage_matches: tuple[TermMatchResult, ...]
    approval_matches: tuple[TermMatchResult, ...]
    ownership_matches: tuple[TermMatchResult, ...]
    contradictions: tuple[ContradictionPairMatch, ...]
    replacements: tuple[ReplacementOutcome, ...]


def is_term_in_brand_scope(
    agreement: AgreementInput,
    term: Term,
    advertiser_brand_id: str,
) -> bool:
    """Return whether ``term`` applies for ``advertiser_brand_id`` under approved Decision #2."""
    if isinstance(term, (UsageTerm, EditingTerm)):
        if term.effect in ("grant", "allow"):
            return agreement.brand_id == advertiser_brand_id
        return True
    if isinstance(term, ApprovalTerm):
        return agreement.brand_id == advertiser_brand_id
    return True


def contradicts_is_conflict(left: MatchKind, right: MatchKind) -> bool:
    """Evaluate the approved ``contradicts`` conflict truth table (Decision #5)."""
    if left == "possible_match" or right == "possible_match":
        return True
    return left != right


def combine_match_kinds(results: tuple[DimensionMatch, ...]) -> MatchKind:
    """Combine dimension matches: any cannot -> cannot, else possible, else clear."""
    if any(item.match == "cannot_match" for item in results):
        return "cannot_match"
    if any(item.match == "possible_match" for item in results):
        return "possible_match"
    return "clear_match"


def match_usage_type(usage_types: UsageTypes, target: UsageType) -> DimensionMatch:
    """Match a single requested usage type (organic never implies paid/whitelisted)."""
    if usage_types.state == "stated":
        if target in usage_types.values:
            return DimensionMatch("usage_type", "clear_match", "MATCHED")
        return DimensionMatch("usage_type", "cannot_match", "EXCLUDED_BY_USAGE_TYPE")
    reason = "USAGE_TYPE_UNSTATED" if usage_types.state == "unstated" else "USAGE_TYPE_UNCLEAR"
    return DimensionMatch("usage_type", "possible_match", reason)


def match_channel(channels: Channels, target: Channel) -> DimensionMatch:
    """Match a single requested channel, treating ``'all'`` as matching every channel."""
    if channels.state == "stated":
        if "all" in channels.values or target in channels.values:
            return DimensionMatch("channel", "clear_match", "MATCHED")
        return DimensionMatch("channel", "cannot_match", "EXCLUDED_BY_CHANNEL")
    reason = "CHANNEL_UNSTATED" if channels.state == "unstated" else "CHANNEL_UNCLEAR"
    return DimensionMatch("channel", "possible_match", reason)


def match_territory(territory: Territory, target_code: str) -> DimensionMatch:
    """Match one ISO alpha-2 country code against a ``Territory`` via T09-A."""
    canonical = normalize_territory_code(target_code)
    if canonical not in ISO_3166_1_ALPHA_2_CODES:
        raise ValueError(f"Target territory must be an ISO alpha-2 code, not {canonical!r}.")
    if territory.state == "stated":
        assert territory.mode is not None
        allowed = resolve_territory_set(territory.mode, territory.codes)
        if canonical in allowed:
            return DimensionMatch("territory", "clear_match", "MATCHED")
        return DimensionMatch("territory", "cannot_match", "EXCLUDED_BY_TERRITORY")
    reason = "TERRITORY_UNSTATED" if territory.state == "unstated" else "TERRITORY_UNCLEAR"
    return DimensionMatch("territory", "possible_match", reason)


def match_window(window: TermWindow, start: date, end: date) -> DimensionMatch:
    """Match an inclusive target range ``[start, end]`` against a resolved ``TermWindow``."""
    _require_calendar_date(start, field_name="start")
    _require_calendar_date(end, field_name="end")
    if end < start:
        raise ValueError("end must not precede start.")

    if isinstance(window, EmptyWindow):
        reason = "AGREEMENT_TERMINATED" if window.reason == "AGREEMENT_TERMINATED" else "REPLACED"
        return DimensionMatch("window", "cannot_match", reason)
    if isinstance(window, UnresolvedWindow):
        return DimensionMatch("window", "possible_match", window.reason)
    if window.end is not None and window.end < start:
        return DimensionMatch("window", "cannot_match", "WINDOW_ENDED")
    if end < window.start:
        return DimensionMatch("window", "cannot_match", "WINDOW_NOT_YET_ACTIVE")
    if start >= window.start and (window.end is None or end <= window.end):
        return DimensionMatch("window", "clear_match", "MATCHED")
    return DimensionMatch("window", "possible_match", "WINDOW_PARTIALLY_OVERLAPS")


def match_edit_type(edit_types: EditTypes, target: EditType) -> DimensionMatch:
    """Match a single requested edit type against an ``EditTypes`` dimension."""
    if edit_types.state == "stated":
        if target in edit_types.values:
            return DimensionMatch("edit_type", "clear_match", "MATCHED")
        return DimensionMatch("edit_type", "cannot_match", "EXCLUDED_BY_EDIT_TYPE")
    reason = "EDIT_TYPE_UNSTATED" if edit_types.state == "unstated" else "EDIT_TYPE_UNCLEAR"
    return DimensionMatch("edit_type", "possible_match", reason)


def match_text_certainty(
    text: Text,
    dimension: Literal["approver", "method"],
) -> DimensionMatch:
    """Classify ``ApprovalTerm`` metadata (unstated/unclear yields ``possible_match``)."""
    if text.state == "stated":
        return DimensionMatch(dimension, "clear_match", "MATCHED")
    reason = f"{dimension.upper()}_{text.state.upper()}"
    return DimensionMatch(dimension, "possible_match", reason)


def resolve_agreement_windows(
    agreement: AgreementInput,
) -> tuple[dict[str, ResolvedTermWindowState], tuple[ReplacementOutcome, ...]]:
    """Resolve effective windows for windowed terms applying ``replaces`` and termination."""
    raw_windows: dict[str, TermWindow] = {}
    term_by_id: dict[str, TermRecord] = {}
    for record in agreement.terms:
        term_by_id[record.term_id] = record
        if isinstance(record.term, (UsageTerm, ExclusivityTerm)):
            raw_windows[record.term_id] = resolve_window(
                record.term.start,
                record.term.end,
                agreement.anchors,
            )

    current_windows = dict(raw_windows)
    rel_ids_by_term: dict[str, set[str]] = {r.term_id: set() for r in agreement.terms}
    rel_kinds_by_term: dict[str, set[RelationKind]] = {r.term_id: set() for r in agreement.terms}
    uncertain_dims_by_term: dict[str, set[UncertaintyDimension]] = {
        r.term_id: set() for r in agreement.terms
    }
    extra_reasons_by_term: dict[str, set[str]] = {r.term_id: set() for r in agreement.terms}
    repl_outcomes_by_term: dict[str, list[ReplacementOutcome]] = {
        r.term_id: [] for r in agreement.terms
    }
    all_replacements: list[ReplacementOutcome] = []

    for rel in sorted(agreement.relations, key=lambda item: item.relation_id):
        rel_ids_by_term[rel.from_term_id].add(rel.relation_id)
        rel_ids_by_term[rel.to_term_id].add(rel.relation_id)
        rel_kinds_by_term[rel.from_term_id].add(rel.relation)
        rel_kinds_by_term[rel.to_term_id].add(rel.relation)

        if rel.relation != "replaces":
            continue

        new_raw = raw_windows.get(rel.from_term_id)
        if rel.effective_from is not None:
            effective = rel.effective_from
        elif isinstance(new_raw, ResolvedWindow):
            effective = ResolvedDate(new_raw.start)
        elif isinstance(new_raw, UnresolvedWindow) and new_raw.start is not None:
            effective = new_raw.start
        else:
            effective = UnresolvedDate(reason="UNCLEAR_TERM")

        is_unresolved = isinstance(effective, UnresolvedDate)
        outcome = ReplacementOutcome(
            relation_id=rel.relation_id,
            from_term_id=rel.from_term_id,
            to_term_id=rel.to_term_id,
            effective_from=effective,
            is_unresolved=is_unresolved,
        )
        all_replacements.append(outcome)
        repl_outcomes_by_term[rel.from_term_id].append(outcome)
        repl_outcomes_by_term[rel.to_term_id].append(outcome)

        if rel.to_term_id in current_windows:
            current_windows[rel.to_term_id] = apply_replacement(
                current_windows[rel.to_term_id],
                ReplacementSpec(effective_from=effective),
            )
            if is_unresolved:
                uncertain_dims_by_term[rel.to_term_id].add("replacement")
                extra_reasons_by_term[rel.to_term_id].add("UNRESOLVED_REPLACEMENT")

        if is_unresolved and rel.from_term_id in current_windows:
            new_win = current_windows[rel.from_term_id]
            if isinstance(new_win, ResolvedWindow):
                current_windows[rel.from_term_id] = UnresolvedWindow(
                    reason="UNCLEAR_TERM",
                    start=ResolvedDate(new_win.start),
                    end=None if new_win.end is None else ResolvedDate(new_win.end),
                )
            uncertain_dims_by_term[rel.from_term_id].add("replacement")
            extra_reasons_by_term[rel.from_term_id].add("UNRESOLVED_REPLACEMENT")

    states: dict[str, ResolvedTermWindowState] = {}
    for term_id in sorted(current_windows):
        record = term_by_id[term_id]
        window = current_windows[term_id]
        if isinstance(record.term, UsageTerm):
            window = apply_termination(window, agreement.termination, effect=record.term.effect)
            if record.term.effect == "grant" and agreement.termination.state == "unresolved":
                uncertain_dims_by_term[term_id].add("termination")
                extra_reasons_by_term[term_id].add("UNRESOLVED_TERMINATION")
        states[term_id] = ResolvedTermWindowState(
            window=window,
            replacements=tuple(repl_outcomes_by_term[term_id]),
            relation_ids=tuple(sorted(rel_ids_by_term[term_id])),
            relation_kinds=tuple(sorted(rel_kinds_by_term[term_id])),
            uncertain_dimensions=tuple(sorted(uncertain_dims_by_term[term_id])),
            reasons=tuple(sorted(extra_reasons_by_term[term_id])),
        )
    return states, tuple(all_replacements)


def _scopes_overlap(scope: Scope, usage_type: UsageType, channel: Channel) -> bool:
    u_match = match_usage_type(scope.usage_types, usage_type)
    c_match = match_channel(scope.channels, channel)
    return u_match.match != "cannot_match" and c_match.match != "cannot_match"


def relevant_editing_windows(
    agreement: AgreementInput,
    window_states: dict[str, ResolvedTermWindowState],
    *,
    usage_type: UsageType,
    channel: Channel,
) -> tuple[TermWindow, ...]:
    """Return effective windows of overlapping same-agreement usage grants (no gap filling)."""
    windows: list[TermWindow] = []
    for record in sorted(agreement.terms, key=lambda item: item.term_id):
        if isinstance(record.term, UsageTerm) and record.term.effect == "grant":
            if _scopes_overlap(record.term.scope, usage_type, channel):
                state = window_states.get(record.term_id)
                if state is not None:
                    windows.append(state.window)
    return tuple(windows)


def _collect_uncertain_dims(
    dim_matches: tuple[DimensionMatch, ...],
    extra: tuple[UncertaintyDimension, ...] = (),
) -> tuple[UncertaintyDimension, ...]:
    dims: set[UncertaintyDimension] = {
        item.dimension for item in dim_matches if item.match == "possible_match"
    }
    dims.update(extra)
    return tuple(sorted(dims))


def _collect_reasons(
    dim_matches: tuple[DimensionMatch, ...],
    extra: tuple[str, ...] = (),
) -> tuple[str, ...]:
    reasons: set[str] = {item.reason for item in dim_matches if item.match != "clear_match"}
    reasons.update(extra)
    return tuple(sorted(reasons))


def _build_usage_term_match(
    agreement: AgreementInput,
    record: TermRecord,
    term: UsageTerm,
    window_state: ResolvedTermWindowState,
    atom: UsageAtom,
    advertiser_brand_id: str,
) -> TermMatchResult:
    brand_ok = is_term_in_brand_scope(agreement, term, advertiser_brand_id)
    dim_matches = (
        match_usage_type(term.scope.usage_types, atom.usage_type),
        match_channel(term.scope.channels, atom.channel),
        match_territory(term.territory, atom.territory),
        match_window(window_state.window, atom.start, atom.end),
    )
    overall = combine_match_kinds(dim_matches)
    return TermMatchResult(
        term_id=record.term_id,
        term_key=record.term_key,
        agreement_id=record.agreement_id,
        rights_version_id=record.rights_version_id,
        payload_hash=record.payload_hash,
        category=term.category,
        effect=term.effect,
        match=overall,
        evidence_refs=record.evidence_refs,
        dimension_matches=dim_matches,
        reasons=_collect_reasons(dim_matches, window_state.reasons),
        uncertain_dimensions=_collect_uncertain_dims(
            dim_matches, window_state.uncertain_dimensions
        ),
        effective_window=window_state.window,
        relation_ids=window_state.relation_ids,
        relation_kinds=window_state.relation_kinds,
        suppressed_by_exception_ids=(),
        uncertain_exception_ids=(),
        brand_in_scope=brand_ok,
    )


def _build_approval_term_match(
    agreement: AgreementInput,
    record: TermRecord,
    term: ApprovalTerm,
    atom: UsageAtom,
    advertiser_brand_id: str,
    rel_ids: tuple[str, ...],
    rel_kinds: tuple[RelationKind, ...],
) -> TermMatchResult:
    brand_ok = is_term_in_brand_scope(agreement, term, advertiser_brand_id)
    dim_matches = (
        match_usage_type(term.scope.usage_types, atom.usage_type),
        match_channel(term.scope.channels, atom.channel),
        match_text_certainty(term.approver, "approver"),
        match_text_certainty(term.method, "method"),
    )
    overall = combine_match_kinds(dim_matches)
    return TermMatchResult(
        term_id=record.term_id,
        term_key=record.term_key,
        agreement_id=record.agreement_id,
        rights_version_id=record.rights_version_id,
        payload_hash=record.payload_hash,
        category=term.category,
        effect=None,
        match=overall,
        evidence_refs=record.evidence_refs,
        dimension_matches=dim_matches,
        reasons=_collect_reasons(dim_matches),
        uncertain_dimensions=_collect_uncertain_dims(dim_matches),
        effective_window=None,
        relation_ids=rel_ids,
        relation_kinds=rel_kinds,
        suppressed_by_exception_ids=(),
        uncertain_exception_ids=(),
        brand_in_scope=brand_ok,
    )


def _build_ownership_term_match(
    agreement: AgreementInput,
    record: TermRecord,
    term: OwnershipTerm,
    advertiser_brand_id: str,
    rel_ids: tuple[str, ...],
    rel_kinds: tuple[RelationKind, ...],
) -> TermMatchResult:
    brand_ok = is_term_in_brand_scope(agreement, term, advertiser_brand_id)
    review_needed = term.kind in ("assigned_to_brand", "joint", "unclear")
    match_kind: MatchKind = "possible_match" if review_needed else "clear_match"
    reasons = (f"OWNERSHIP_{term.kind.upper()}",) if review_needed else ()
    return TermMatchResult(
        term_id=record.term_id,
        term_key=record.term_key,
        agreement_id=record.agreement_id,
        rights_version_id=record.rights_version_id,
        payload_hash=record.payload_hash,
        category=term.category,
        effect=None,
        match=match_kind,
        evidence_refs=record.evidence_refs,
        dimension_matches=(),
        reasons=reasons,
        uncertain_dimensions=(),
        effective_window=None,
        relation_ids=rel_ids,
        relation_kinds=rel_kinds,
        suppressed_by_exception_ids=(),
        uncertain_exception_ids=(),
        brand_in_scope=brand_ok,
    )


def match_atom(
    atom: UsageAtom,
    context: EvaluationContext,
    *,
    advertiser_brand_id: str,
) -> AtomMatchResult:
    """Match all relevant terms and relations in ``context`` against one ``UsageAtom``."""
    _require_non_blank_str(advertiser_brand_id, field_name="advertiser_brand_id")

    usage_results: dict[str, TermMatchResult] = {}
    approval_results: list[TermMatchResult] = []
    ownership_results: list[TermMatchResult] = []
    contradictions: list[ContradictionPairMatch] = []
    all_replacements: list[ReplacementOutcome] = []

    for agreement in sorted(context.agreements, key=lambda item: item.agreement_id):
        if agreement.rights_version_id is None:
            continue

        window_states, replacements = resolve_agreement_windows(agreement)
        all_replacements.extend(replacements)

        rel_ids_by_term: dict[str, set[str]] = {r.term_id: set() for r in agreement.terms}
        rel_kinds_by_term: dict[str, set[RelationKind]] = {
            r.term_id: set() for r in agreement.terms
        }
        for rel in agreement.relations:
            rel_ids_by_term[rel.from_term_id].add(rel.relation_id)
            rel_ids_by_term[rel.to_term_id].add(rel.relation_id)
            rel_kinds_by_term[rel.from_term_id].add(rel.relation)
            rel_kinds_by_term[rel.to_term_id].add(rel.relation)

        local_usage: dict[str, TermMatchResult] = {}
        for record in sorted(agreement.terms, key=lambda item: item.term_id):
            rel_ids = tuple(sorted(rel_ids_by_term[record.term_id]))
            rel_kinds = tuple(sorted(rel_kinds_by_term[record.term_id]))
            if isinstance(record.term, UsageTerm):
                matched = _build_usage_term_match(
                    agreement,
                    record,
                    record.term,
                    window_states[record.term_id],
                    atom,
                    advertiser_brand_id,
                )
                local_usage[record.term_id] = matched
            elif isinstance(record.term, ApprovalTerm):
                approval_results.append(
                    _build_approval_term_match(
                        agreement,
                        record,
                        record.term,
                        atom,
                        advertiser_brand_id,
                        rel_ids,
                        rel_kinds,
                    )
                )
            elif isinstance(record.term, OwnershipTerm):
                ownership_results.append(
                    _build_ownership_term_match(
                        agreement,
                        record,
                        record.term,
                        advertiser_brand_id,
                        rel_ids,
                        rel_kinds,
                    )
                )

        # Apply exception_to (within same agreement, opposite effects).
        suppressed: dict[str, set[str]] = {tid: set() for tid in local_usage}
        uncertain_exc: dict[str, set[str]] = {tid: set() for tid in local_usage}
        for rel in sorted(agreement.relations, key=lambda item: item.relation_id):
            if rel.relation != "exception_to":
                continue
            exc = local_usage.get(rel.from_term_id)
            base = local_usage.get(rel.to_term_id)
            if exc is None or base is None:
                continue
            if not exc.brand_in_scope or not base.brand_in_scope:
                continue
            if exc.match == "clear_match":
                suppressed[base.term_id].add(rel.relation_id)
            elif exc.match == "possible_match":
                uncertain_exc[base.term_id].add(rel.relation_id)

        for tid, item in sorted(local_usage.items()):
            sup_ids = tuple(sorted(suppressed[tid]))
            unc_ids = tuple(sorted(uncertain_exc[tid]))
            if sup_ids or unc_ids:
                extra_dims: set[UncertaintyDimension] = set(item.uncertain_dimensions)
                extra_reasons: set[str] = set(item.reasons)
                if unc_ids:
                    extra_dims.add("exception")
                    extra_reasons.add("POSSIBLE_EXCEPTION")
                if sup_ids:
                    extra_reasons.add("SUPPRESSED_BY_EXCEPTION")
                item = TermMatchResult(
                    term_id=item.term_id,
                    term_key=item.term_key,
                    agreement_id=item.agreement_id,
                    rights_version_id=item.rights_version_id,
                    payload_hash=item.payload_hash,
                    category=item.category,
                    effect=item.effect,
                    match=item.match,
                    evidence_refs=item.evidence_refs,
                    dimension_matches=item.dimension_matches,
                    reasons=tuple(sorted(extra_reasons)),
                    uncertain_dimensions=tuple(sorted(extra_dims)),
                    effective_window=item.effective_window,
                    relation_ids=item.relation_ids,
                    relation_kinds=item.relation_kinds,
                    suppressed_by_exception_ids=sup_ids,
                    uncertain_exception_ids=unc_ids,
                    brand_in_scope=item.brand_in_scope,
                )
            usage_results[tid] = item

        for rel in sorted(agreement.relations, key=lambda item: item.relation_id):
            if rel.relation != "contradicts":
                continue
            left = usage_results.get(rel.from_term_id)
            right = usage_results.get(rel.to_term_id)
            if left is None or right is None:
                continue
            if not left.brand_in_scope or not right.brand_in_scope:
                continue
            contradictions.append(
                ContradictionPairMatch(
                    relation_id=rel.relation_id,
                    agreement_id=rel.agreement_id,
                    rights_version_id=rel.rights_version_id,
                    from_term_match=left,
                    to_term_match=right,
                    is_conflict=contradicts_is_conflict(left.match, right.match),
                )
            )

    all_replacements.sort(key=lambda item: item.relation_id)
    contradictions.sort(key=lambda item: item.relation_id)
    return AtomMatchResult(
        atom=atom,
        usage_matches=tuple(usage_results[k] for k in sorted(usage_results)),
        approval_matches=tuple(
            sorted(approval_results, key=lambda item: (item.agreement_id, item.term_id))
        ),
        ownership_matches=tuple(
            sorted(ownership_results, key=lambda item: (item.agreement_id, item.term_id))
        ),
        contradictions=tuple(contradictions),
        replacements=tuple(all_replacements),
    )


def _serialize_date_or_unresolved(
    value: ResolvedDate | UnresolvedDate | None,
) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, ResolvedDate):
        return {"kind": "resolved", "value": value.value.isoformat()}
    return {"kind": "unresolved", "reason": value.reason, "anchor": value.anchor}


def canonical_inputs_json(request: UsageRequest, context: EvaluationContext) -> str:
    """Serialize evaluation inputs deterministically for hashing and replay checks."""
    territories: str | list[str] = (
        "WORLDWIDE" if request.territories == "WORLDWIDE" else sorted(request.territories)
    )
    payload: dict[str, Any] = {
        "versions": {
            "iso_3166_1_alpha_2": ISO_3166_1_ALPHA_2_VERSION,
            "region_table": REGION_TABLE_VERSION,
        },
        "request": {
            "brand_id": request.brand_id,
            "usage_type": request.usage_type,
            "channel": request.channel,
            "territories": territories,
            "start": request.start.isoformat(),
            "end": request.end.isoformat(),
            "edits": sorted(request.edits),
        },
        "agreements": [
            {
                "agreement_id": ag.agreement_id,
                "brand_id": ag.brand_id,
                "rights_version_id": ag.rights_version_id,
                "has_unreviewed_document": ag.has_unreviewed_document,
                "anchors": {
                    "signature": ag.anchors.signature.isoformat()
                    if ag.anchors.signature is not None
                    else None,
                    "delivery": ag.anchors.delivery.isoformat()
                    if ag.anchors.delivery is not None
                    else None,
                    "first_publication": ag.anchors.first_publication.isoformat()
                    if ag.anchors.first_publication is not None
                    else None,
                    "campaign_end": ag.anchors.campaign_end.isoformat()
                    if ag.anchors.campaign_end is not None
                    else None,
                },
                "termination": {
                    "state": ag.termination.state,
                    "effective_on": ag.termination.effective_on.isoformat()
                    if ag.termination.effective_on is not None
                    else None,
                },
                "category_states": [
                    [cat, state]
                    for cat, state in sorted(ag.category_states, key=lambda pair: pair[0])
                ],
                "terms": [
                    {
                        "term_id": t.term_id,
                        "term_key": t.term_key,
                        "agreement_id": t.agreement_id,
                        "rights_version_id": t.rights_version_id,
                        "payload_hash": t.payload_hash,
                        "term": t.term.model_dump(mode="json"),
                        "evidence_refs": list(t.evidence_refs),
                    }
                    for t in sorted(ag.terms, key=lambda item: item.term_id)
                ],
                "relations": [
                    {
                        "relation_id": r.relation_id,
                        "agreement_id": r.agreement_id,
                        "rights_version_id": r.rights_version_id,
                        "relation": r.relation,
                        "from_term_id": r.from_term_id,
                        "to_term_id": r.to_term_id,
                        "effective_from": _serialize_date_or_unresolved(r.effective_from),
                    }
                    for r in sorted(ag.relations, key=lambda item: item.relation_id)
                ],
            }
            for ag in sorted(context.agreements, key=lambda item: item.agreement_id)
        ],
        "approvals": [
            {
                "approval_id": ap.approval_id,
                "term_key": ap.term_key,
                "payload_hash": ap.payload_hash,
                "status": ap.status,
                "valid_from": ap.valid_from.isoformat(),
                "valid_to": ap.valid_to.isoformat(),
            }
            for ap in sorted(context.approvals, key=lambda item: item.approval_id)
        ],
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def inputs_hash(request: UsageRequest, context: EvaluationContext) -> str:
    """Compute the deterministic SHA-256 hex digest of canonical evaluation inputs."""
    return hashlib.sha256(canonical_inputs_json(request, context).encode("utf-8")).hexdigest()
