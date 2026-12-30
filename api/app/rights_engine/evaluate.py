"""Deterministic rights evaluation engine (Blueprint Sec. 15, T10-B).

Pure evaluation pipeline: Step 1 safety gates, Step 3 ordinal-safe atomisation,
Step 4 approval/precondition satisfaction, Step 5 Rules 1-11 for usage atoms
and editing checks, and Step 6 aggregation with ``covered_until``.

Imports only Python standard-library modules and existing ``app.rights_engine``
modules. Contains no database, network, filesystem, environment, clock, or LLM
code, and no T10-C explanation templates or ``RequiredAction`` strings.
"""

from dataclasses import dataclass
from datetime import date
from typing import Literal

from app.rights_engine.dates import (
    ResolvedDate,
    ResolvedWindow,
    TermWindow,
    UnresolvedWindow,
    resolve_window,
)
from app.rights_engine.matching import (
    AgreementInput,
    ApprovalRecord,
    DimensionMatch,
    EvaluationContext,
    MatchKind,
    RelationKind,
    ResolvedTermWindowState,
    TermMatchResult,
    TermRecord,
    UsageAtom,
    UsageRequest,
    combine_match_kinds,
    contradicts_is_conflict,
    inputs_hash,
    is_term_in_brand_scope,
    match_atom,
    match_channel,
    match_edit_type,
    match_usage_type,
    resolve_agreement_windows,
)
from app.rights_engine.types import EditingTerm, EditType, OwnershipTerm, UsageTerm

ENGINE_VERSION: str = "2.0.0"

AtomState = Literal["ALLOW", "DENY", "CONFLICT", "UNKNOWN", "CONDITIONAL", "EXPIRED", "NONE"]
Outcome = Literal[
    "PERMITTED_UNDER_RECORDED_TERMS",
    "NOT_PERMITTED",
    "REQUIRES_REVIEW",
    "EXPIRED",
]
ReasonCode = Literal[
    "NO_LINKED_AGREEMENT",
    "NO_PUBLISHED_RIGHTS",
    "UNREVIEWED_DOCUMENT",
    "CATEGORY_UNCLEAR",
    "CONFLICTING_TERMS",
    "EXPLICIT_PROHIBITION",
    "UNCLEAR_TERM",
    "ANCHOR_DATE_MISSING",
    "PRECONDITION_UNMET",
    "OWNERSHIP_REVIEW",
    "LICENCE_ENDED",
    "AGREEMENT_TERMINATED",
    "BRAND_NOT_LICENSED",
    "USAGE_TYPE_NOT_GRANTED",
    "CHANNEL_NOT_GRANTED",
    "TERRITORY_NOT_GRANTED",
    "NOT_YET_ACTIVE",
    "NO_GRANT_FOR_DATES",
    "EDIT_NOT_GRANTED",
]

_GATING_CATEGORIES = ("usage", "approval", "termination")


@dataclass(frozen=True, slots=True)
class TermProvenance:
    """Opaque provenance linking an evaluation step back to its confirmed term."""

    term_id: str
    term_key: str
    agreement_id: str
    rights_version_id: str
    payload_hash: str
    evidence_refs: tuple[str, ...]
    relation_ids: tuple[str, ...]
    relation_kinds: tuple[RelationKind, ...]


@dataclass(frozen=True, slots=True)
class ApprovalTrace:
    """Provenance for an approval/revocation record consulted on a segment."""

    approval_id: str
    term_key: str
    payload_hash: str
    status: Literal["met", "revoked"]
    valid_from: date
    valid_to: date


@dataclass(frozen=True, slots=True)
class DateSegment:
    """Inclusive calendar-date segment produced by atomisation."""

    start: date
    end: date

    def __post_init__(self) -> None:
        if self.end < self.start:
            raise ValueError("DateSegment.end must not precede DateSegment.start.")


@dataclass(frozen=True, slots=True)
class AtomTrace:
    """Per-atom usage state, reasons, term provenance, and approval trace."""

    territory: str
    start: date
    end: date
    state: AtomState
    reason_codes: tuple[ReasonCode, ...]
    provenance: tuple[TermProvenance, ...]
    approvals: tuple[ApprovalTrace, ...]


@dataclass(frozen=True, slots=True)
class EditCheckResult:
    """Per-(edit, segment) result preserving inherited usage-grant provenance."""

    edit: EditType
    start: date
    end: date
    state: AtomState
    reason_codes: tuple[ReasonCode, ...]
    provenance: tuple[TermProvenance, ...]
    inherited_grant_ids: tuple[str, ...]
    inherited_windows: tuple[TermWindow, ...]


@dataclass(frozen=True, slots=True)
class Decision:
    """Complete deterministic rights-evaluation decision."""

    outcome: Outcome
    reason_codes: tuple[ReasonCode, ...]
    atoms: tuple[AtomTrace, ...]
    edit_checks: tuple[EditCheckResult, ...]
    covered_until: date | None
    rights_version_ids: tuple[str, ...]
    inputs_hash: str
    engine_version: str


def _provenance_from_match(item: TermMatchResult) -> TermProvenance:
    return TermProvenance(
        term_id=item.term_id,
        term_key=item.term_key,
        agreement_id=item.agreement_id,
        rights_version_id=item.rights_version_id,
        payload_hash=item.payload_hash,
        evidence_refs=item.evidence_refs,
        relation_ids=item.relation_ids,
        relation_kinds=item.relation_kinds,
    )


def _sorted_provenance(items: list[TermMatchResult]) -> tuple[TermProvenance, ...]:
    by_key: dict[tuple[str, str], TermProvenance] = {}
    for item in items:
        by_key[(item.agreement_id, item.term_id)] = _provenance_from_match(item)
    return tuple(by_key[k] for k in sorted(by_key))


def _approval_trace(record: ApprovalRecord) -> ApprovalTrace:
    return ApprovalTrace(
        approval_id=record.approval_id,
        term_key=record.term_key,
        payload_hash=record.payload_hash,
        status=record.status,
        valid_from=record.valid_from,
        valid_to=record.valid_to,
    )


def _evaluate_gates(request: UsageRequest, context: EvaluationContext) -> tuple[ReasonCode, ...]:
    if not context.agreements:
        return ("NO_LINKED_AGREEMENT",)

    codes: set[ReasonCode] = set()
    for ag in context.agreements:
        if ag.rights_version_id is None:
            codes.add("NO_PUBLISHED_RIGHTS")
        if ag.has_unreviewed_document:
            codes.add("UNREVIEWED_DOCUMENT")
        for cat, state in ag.category_states:
            if state != "unclear":
                continue
            if cat in _GATING_CATEGORIES or (cat == "editing" and bool(request.edits)):
                codes.add("CATEGORY_UNCLEAR")
    return tuple(sorted(codes))


def _add_cut_ordinal(cuts: set[int], ordinal: int, low: int, high: int) -> None:
    if low <= ordinal <= high:
        cuts.add(ordinal)


def atomise_segments(
    request: UsageRequest,
    context: EvaluationContext,
) -> tuple[DateSegment, ...]:
    """Partition ``[request.start, request.end]`` using overflow-safe ordinal cut points."""
    start_ord = request.start.toordinal()
    end_excl_ord = request.end.toordinal() + 1
    cuts: set[int] = {start_ord, end_excl_ord}

    for ag in sorted(context.agreements, key=lambda item: item.agreement_id):
        if ag.rights_version_id is None:
            continue
        states, replacements = resolve_agreement_windows(ag)
        for state in states.values():
            if isinstance(state.window, ResolvedWindow):
                _add_cut_ordinal(cuts, state.window.start.toordinal(), start_ord, end_excl_ord)
                if state.window.end is not None:
                    _add_cut_ordinal(
                        cuts, state.window.end.toordinal() + 1, start_ord, end_excl_ord
                    )
        for rec in ag.terms:
            if isinstance(rec.term, UsageTerm):
                raw_win = resolve_window(rec.term.start, rec.term.end, ag.anchors)
                if isinstance(raw_win, ResolvedWindow):
                    _add_cut_ordinal(cuts, raw_win.start.toordinal(), start_ord, end_excl_ord)
                    if raw_win.end is not None:
                        _add_cut_ordinal(cuts, raw_win.end.toordinal() + 1, start_ord, end_excl_ord)
        for repl in replacements:
            if isinstance(repl.effective_from, ResolvedDate):
                _add_cut_ordinal(
                    cuts, repl.effective_from.value.toordinal(), start_ord, end_excl_ord
                )
        if ag.termination.state == "confirmed" and ag.termination.effective_on is not None:
            _add_cut_ordinal(cuts, ag.termination.effective_on.toordinal(), start_ord, end_excl_ord)

    for ap in context.approvals:
        _add_cut_ordinal(cuts, ap.valid_from.toordinal(), start_ord, end_excl_ord)
        _add_cut_ordinal(cuts, ap.valid_to.toordinal() + 1, start_ord, end_excl_ord)

    ordered = sorted(cuts)
    return tuple(
        DateSegment(
            start=date.fromordinal(ordered[i]),
            end=date.fromordinal(ordered[i + 1] - 1),
        )
        for i in range(len(ordered) - 1)
    )


def atomise_request(
    request: UsageRequest,
    context: EvaluationContext,
) -> tuple[tuple[DateSegment, ...], tuple[UsageAtom, ...]]:
    """Return disjoint segments and sorted ``(territory × segment)`` usage atoms."""
    segments = atomise_segments(request, context)
    territories = request.expanded_territories()
    atoms = tuple(
        UsageAtom(
            territory=territory,
            start=seg.start,
            end=seg.end,
            usage_type=request.usage_type,
            channel=request.channel,
        )
        for seg in segments
        for territory in territories
    )
    return segments, atoms


def evaluate_approvals_on_segment(
    term_key: str,
    payload_hash: str,
    seg_start: date,
    seg_end: date,
    approvals: tuple[ApprovalRecord, ...],
) -> tuple[bool, tuple[ApprovalTrace, ...]]:
    """Check whether ``(term_key, payload_hash)`` is covered by unrevoked ``met`` intervals.

    Uses ordinal interval merging and revocation subtraction so multi-record
    ``met`` coverage combines cleanly while any overlapping ``revoked`` record
    overrides ``met`` on those dates.
    """
    target_start = seg_start.toordinal()
    target_end = seg_end.toordinal()

    relevant: list[ApprovalRecord] = []
    met_intervals: list[tuple[int, int]] = []
    revoked_intervals: list[tuple[int, int]] = []

    for ap in sorted(approvals, key=lambda item: item.approval_id):
        if ap.term_key != term_key or ap.payload_hash != payload_hash:
            continue
        ap_start = ap.valid_from.toordinal()
        ap_end = ap.valid_to.toordinal()
        if ap_end < target_start or ap_start > target_end:
            continue
        relevant.append(ap)
        clipped = (max(ap_start, target_start), min(ap_end, target_end))
        if ap.status == "met":
            met_intervals.append(clipped)
        else:
            revoked_intervals.append(clipped)

    traces = tuple(_approval_trace(ap) for ap in relevant)
    if not met_intervals:
        return False, traces

    # Merge met intervals.
    met_intervals.sort()
    merged_met: list[tuple[int, int]] = [met_intervals[0]]
    for s, e in met_intervals[1:]:
        prev_s, prev_e = merged_met[-1]
        if s <= prev_e + 1:
            merged_met[-1] = (prev_s, max(prev_e, e))
        else:
            merged_met.append((s, e))

    # Subtract every revoked interval from merged met intervals.
    remaining = merged_met
    for rev_s, rev_e in sorted(revoked_intervals):
        next_remaining: list[tuple[int, int]] = []
        for ms, me in remaining:
            if rev_e < ms or rev_s > me:
                next_remaining.append((ms, me))
                continue
            if rev_s > ms:
                next_remaining.append((ms, rev_s - 1))
            if rev_e < me:
                next_remaining.append((rev_e + 1, me))
        remaining = next_remaining

    satisfied = len(remaining) == 1 and remaining[0] == (target_start, target_end)
    return satisfied, traces


def _dim_match(item: TermMatchResult, name: str) -> DimensionMatch:
    for dm in item.dimension_matches:
        if dm.dimension == name:
            return dm
    raise ValueError(f"Missing dimension match {name!r} on term {item.term_id!r}.")


def _has_ownership_review(
    ownership_matches: tuple[TermMatchResult, ...],
    context: EvaluationContext,
) -> bool:
    if any(item.match == "possible_match" for item in ownership_matches):
        return True
    for ag in context.agreements:
        for cat, state in ag.category_states:
            if cat == "ownership" and state == "unclear":
                return True
    return False


def _reason_for_possible(items: list[TermMatchResult]) -> tuple[ReasonCode, ...]:
    codes: set[ReasonCode] = set()
    for item in items:
        has_anchor = "ANCHOR_DATE_MISSING" in item.reasons
        other_reasons = [r for r in item.reasons if r != "ANCHOR_DATE_MISSING"]
        if has_anchor:
            codes.add("ANCHOR_DATE_MISSING")
        if other_reasons or not has_anchor:
            codes.add("UNCLEAR_TERM")
    return tuple(sorted(codes))


def _evaluate_none_reason(
    all_grants: list[TermMatchResult],
) -> ReasonCode:
    step1 = [g for g in all_grants if g.brand_in_scope]
    if not step1:
        return "BRAND_NOT_LICENSED"
    step2 = [g for g in step1 if _dim_match(g, "usage_type").match != "cannot_match"]
    if not step2:
        return "USAGE_TYPE_NOT_GRANTED"
    step3 = [g for g in step2 if _dim_match(g, "channel").match != "cannot_match"]
    if not step3:
        return "CHANNEL_NOT_GRANTED"
    step4 = [g for g in step3 if _dim_match(g, "territory").match != "cannot_match"]
    if not step4:
        return "TERRITORY_NOT_GRANTED"
    if any(_dim_match(g, "window").reason == "WINDOW_NOT_YET_ACTIVE" for g in step4):
        return "NOT_YET_ACTIVE"
    return "NO_GRANT_FOR_DATES"


def _evaluate_usage_atom(
    atom: UsageAtom,
    request: UsageRequest,
    context: EvaluationContext,
    agreements_by_id: dict[str, AgreementInput],
    terms_by_id: dict[str, TermRecord],
    raw_windows_by_id: dict[str, TermWindow],
) -> AtomTrace:
    matched = match_atom(atom, context, advertiser_brand_id=request.brand_id)

    all_grants = [m for m in matched.usage_matches if m.effect == "grant"]
    active_grants = [
        m for m in all_grants if m.brand_in_scope and not m.suppressed_by_exception_ids
    ]
    active_prohibs = [
        m
        for m in matched.usage_matches
        if m.effect == "prohibition" and m.brand_in_scope and not m.suppressed_by_exception_ids
    ]

    clear_grants = [m for m in active_grants if m.match == "clear_match"]
    possible_grants = [m for m in active_grants if m.match == "possible_match"]
    clear_prohibs = [m for m in active_prohibs if m.match == "clear_match"]
    possible_prohibs = [m for m in active_prohibs if m.match == "possible_match"]

    in_scope_approvals = [m for m in matched.approval_matches if m.brand_in_scope]
    clear_approvals = [m for m in in_scope_approvals if m.match == "clear_match"]
    possible_approvals = [m for m in in_scope_approvals if m.match == "possible_match"]

    # Rule 1: contradicts pair disagrees (already brand-scope filtered in matching.py).
    conflicts = [c for c in matched.contradictions if c.is_conflict]
    if conflicts:
        prov_items: list[TermMatchResult] = []
        for c in conflicts:
            prov_items.extend((c.from_term_match, c.to_term_match))
        return AtomTrace(
            atom.territory,
            atom.start,
            atom.end,
            "CONFLICT",
            ("CONFLICTING_TERMS",),
            _sorted_provenance(prov_items),
            (),
        )

    # Rule 2: clear grant + clear prohibition.
    if clear_grants and clear_prohibs:
        return AtomTrace(
            atom.territory,
            atom.start,
            atom.end,
            "CONFLICT",
            ("CONFLICTING_TERMS",),
            _sorted_provenance(clear_grants + clear_prohibs),
            (),
        )

    # Rule 3: clear prohibition + possible grant.
    if clear_prohibs and possible_grants:
        return AtomTrace(
            atom.territory,
            atom.start,
            atom.end,
            "CONFLICT",
            ("CONFLICTING_TERMS",),
            _sorted_provenance(clear_prohibs + possible_grants),
            (),
        )

    # Rule 4: clear prohibition.
    if clear_prohibs:
        return AtomTrace(
            atom.territory,
            atom.start,
            atom.end,
            "DENY",
            ("EXPLICIT_PROHIBITION",),
            _sorted_provenance(clear_prohibs),
            (),
        )

    # Rule 5: clear grant + possible prohibition or possible approval
    # (Decision #5: requires a clear grant).
    if clear_grants and (possible_prohibs or possible_approvals):
        return AtomTrace(
            atom.territory,
            atom.start,
            atom.end,
            "UNKNOWN",
            ("UNCLEAR_TERM",),
            _sorted_provenance(clear_grants + possible_prohibs + possible_approvals),
            (),
        )

    # Rule 6 & 7: clear grant precondition + approval checks (never merge separate grants).
    if clear_grants:
        all_traces: dict[str, ApprovalTrace] = {}
        approvals_ok = True
        for ap in clear_approvals:
            ok, ap_traces = evaluate_approvals_on_segment(
                ap.term_key, ap.payload_hash, atom.start, atom.end, context.approvals
            )
            for tr in ap_traces:
                all_traces[tr.approval_id] = tr
            if not ok:
                approvals_ok = False

        satisfied_grants: list[TermMatchResult] = []
        if approvals_ok:
            for grant in clear_grants:
                term_obj = terms_by_id[grant.term_id].term
                assert isinstance(term_obj, UsageTerm)
                if not term_obj.preconditions:
                    satisfied_grants.append(grant)
                    continue
                ok, gr_traces = evaluate_approvals_on_segment(
                    grant.term_key, grant.payload_hash, atom.start, atom.end, context.approvals
                )
                for tr in gr_traces:
                    all_traces[tr.approval_id] = tr
                if ok:
                    satisfied_grants.append(grant)
        else:
            for grant in clear_grants:
                term_obj = terms_by_id[grant.term_id].term
                assert isinstance(term_obj, UsageTerm)
                if term_obj.preconditions:
                    _, gr_traces = evaluate_approvals_on_segment(
                        grant.term_key, grant.payload_hash, atom.start, atom.end, context.approvals
                    )
                    for tr in gr_traces:
                        all_traces[tr.approval_id] = tr

        ordered_traces = tuple(all_traces[k] for k in sorted(all_traces))
        if satisfied_grants:
            return AtomTrace(
                atom.territory,
                atom.start,
                atom.end,
                "ALLOW",
                (),
                _sorted_provenance(satisfied_grants + clear_approvals),
                ordered_traces,
            )
        return AtomTrace(
            atom.territory,
            atom.start,
            atom.end,
            "CONDITIONAL",
            ("PRECONDITION_UNMET",),
            _sorted_provenance(clear_grants + clear_approvals),
            ordered_traces,
        )

    # Rule 8: possible grant or possible prohibition.
    if possible_grants or possible_prohibs:
        items = possible_grants + possible_prohibs
        return AtomTrace(
            atom.territory,
            atom.start,
            atom.end,
            "UNKNOWN",
            _reason_for_possible(items),
            _sorted_provenance(items),
            (),
        )

    # Precompute Rule 10 candidates so Decision #4 can preserve expiry provenance under Rule 9.
    terminated_grants: list[TermMatchResult] = []
    ended_grants: list[TermMatchResult] = []
    for grant in active_grants:
        if (
            _dim_match(grant, "usage_type").match != "clear_match"
            or _dim_match(grant, "channel").match != "clear_match"
            or _dim_match(grant, "territory").match != "clear_match"
        ):
            continue
        win_dim = _dim_match(grant, "window")
        ag = agreements_by_id[grant.agreement_id]
        raw_win = raw_windows_by_id.get(grant.term_id)
        if win_dim.reason == "AGREEMENT_TERMINATED":
            terminated_grants.append(grant)
        elif win_dim.reason == "WINDOW_ENDED":
            if (
                ag.termination.state == "confirmed"
                and ag.termination.effective_on is not None
                and isinstance(raw_win, ResolvedWindow)
                and raw_win.start < ag.termination.effective_on <= atom.start
                and (raw_win.end is None or ag.termination.effective_on <= raw_win.end)
            ):
                terminated_grants.append(grant)
            else:
                ended_grants.append(grant)

    # Rule 9: ownership review strictly precedes Rule 10 (Decision #4).
    if _has_ownership_review(matched.ownership_matches, context):
        review_own = [m for m in matched.ownership_matches if m.match == "possible_match"]
        return AtomTrace(
            atom.territory,
            atom.start,
            atom.end,
            "UNKNOWN",
            ("OWNERSHIP_REVIEW",),
            _sorted_provenance(review_own + terminated_grants + ended_grants),
            (),
        )

    # Rule 10: EXPIRED (Decision #3: AGREEMENT_TERMINATED primary when both apply).
    if terminated_grants or ended_grants:
        exp_codes: list[ReasonCode] = []
        if terminated_grants:
            exp_codes.append("AGREEMENT_TERMINATED")
        if ended_grants:
            exp_codes.append("LICENCE_ENDED")
        return AtomTrace(
            atom.territory,
            atom.start,
            atom.end,
            "EXPIRED",
            tuple(exp_codes),
            _sorted_provenance(terminated_grants + ended_grants),
            (),
        )

    # Rule 11: NONE with ordered filter chain.
    none_reason = _evaluate_none_reason(all_grants)
    return AtomTrace(
        atom.territory,
        atom.start,
        atom.end,
        "NONE",
        (none_reason,),
        _sorted_provenance(all_grants),
        (),
    )


def _evaluate_edit_segment(
    edit: EditType,
    segment: DateSegment,
    request: UsageRequest,
    context: EvaluationContext,
    window_states_by_ag: dict[str, dict[str, ResolvedTermWindowState]],
) -> EditCheckResult:
    local_matches: dict[str, TermMatchResult] = {}
    all_inherited_grant_ids: set[str] = set()
    all_inherited_windows: list[TermWindow] = []
    ownership_matches: list[TermMatchResult] = []
    edit_conflicts: list[tuple[TermMatchResult, TermMatchResult]] = []

    for ag in sorted(context.agreements, key=lambda item: item.agreement_id):
        if ag.rights_version_id is None:
            continue
        wstates = window_states_by_ag[ag.agreement_id]

        # Collect relevant same-agreement usage grant IDs and effective windows (no gap filling).
        grant_ids: list[str] = []
        grant_windows: list[TermWindow] = []
        for rec in sorted(ag.terms, key=lambda item: item.term_id):
            if isinstance(rec.term, UsageTerm) and rec.term.effect == "grant":
                if (
                    match_usage_type(rec.term.scope.usage_types, request.usage_type).match
                    != "cannot_match"
                    and match_channel(rec.term.scope.channels, request.channel).match
                    != "cannot_match"
                ):
                    grant_ids.append(rec.term_id)
                    grant_windows.append(wstates[rec.term_id].window)

        all_inherited_grant_ids.update(grant_ids)
        all_inherited_windows.extend(grant_windows)

        # Decision #2: covering resolved window establishes scope; unrelated unresolved window
        # does not erase it; no resolved cover + unresolved window -> possible_match; else cannot.
        covering_resolved = any(
            isinstance(w, ResolvedWindow)
            and segment.start >= w.start
            and (w.end is None or segment.end <= w.end)
            for w in grant_windows
        )
        has_unresolved = any(isinstance(w, UnresolvedWindow) for w in grant_windows)
        if covering_resolved:
            win_dim = DimensionMatch("window", "clear_match", "MATCHED")
        elif has_unresolved:
            anchor_missing = any(
                isinstance(w, UnresolvedWindow) and w.reason == "ANCHOR_DATE_MISSING"
                for w in grant_windows
            )
            win_dim = DimensionMatch(
                "window",
                "possible_match",
                "ANCHOR_DATE_MISSING" if anchor_missing else "UNCLEAR_TERM",
            )
        else:
            win_dim = DimensionMatch("window", "cannot_match", "NO_OVERLAPPING_USAGE_GRANT")

        rel_ids_by_term: dict[str, set[str]] = {r.term_id: set() for r in ag.terms}
        rel_kinds_by_term: dict[str, set[RelationKind]] = {r.term_id: set() for r in ag.terms}
        for rel in ag.relations:
            rel_ids_by_term[rel.from_term_id].add(rel.relation_id)
            rel_ids_by_term[rel.to_term_id].add(rel.relation_id)
            rel_kinds_by_term[rel.from_term_id].add(rel.relation)
            rel_kinds_by_term[rel.to_term_id].add(rel.relation)

        ag_edit_matches: dict[str, TermMatchResult] = {}
        for rec in sorted(ag.terms, key=lambda item: item.term_id):
            r_ids = tuple(sorted(rel_ids_by_term[rec.term_id]))
            r_kinds = tuple(sorted(rel_kinds_by_term[rec.term_id]))
            if isinstance(rec.term, OwnershipTerm):
                review = rec.term.kind in ("assigned_to_brand", "joint", "unclear")
                ownership_matches.append(
                    TermMatchResult(
                        term_id=rec.term_id,
                        term_key=rec.term_key,
                        agreement_id=rec.agreement_id,
                        rights_version_id=rec.rights_version_id,
                        payload_hash=rec.payload_hash,
                        category=rec.term.category,
                        effect=None,
                        match="possible_match" if review else "clear_match",
                        evidence_refs=rec.evidence_refs,
                        dimension_matches=(),
                        reasons=(f"OWNERSHIP_{rec.term.kind.upper()}",) if review else (),
                        uncertain_dimensions=(),
                        effective_window=None,
                        relation_ids=r_ids,
                        relation_kinds=r_kinds,
                        suppressed_by_exception_ids=(),
                        uncertain_exception_ids=(),
                        brand_in_scope=True,
                    )
                )
                continue
            if not isinstance(rec.term, EditingTerm):
                continue
            brand_ok = is_term_in_brand_scope(ag, rec.term, request.brand_id)
            dims = (
                match_usage_type(rec.term.scope.usage_types, request.usage_type),
                match_channel(rec.term.scope.channels, request.channel),
                match_edit_type(rec.term.edits, edit),
                win_dim,
            )
            overall: MatchKind = combine_match_kinds(dims)
            reasons = tuple(sorted({d.reason for d in dims if d.match != "clear_match"}))
            ag_edit_matches[rec.term_id] = TermMatchResult(
                term_id=rec.term_id,
                term_key=rec.term_key,
                agreement_id=rec.agreement_id,
                rights_version_id=rec.rights_version_id,
                payload_hash=rec.payload_hash,
                category=rec.term.category,
                effect=rec.term.effect,
                match=overall,
                evidence_refs=rec.evidence_refs,
                dimension_matches=dims,
                reasons=reasons,
                uncertain_dimensions=tuple(
                    sorted({d.dimension for d in dims if d.match == "possible_match"})
                ),
                effective_window=None,
                relation_ids=r_ids,
                relation_kinds=r_kinds,
                suppressed_by_exception_ids=(),
                uncertain_exception_ids=(),
                brand_in_scope=brand_ok,
            )

        # Apply EditingTerm exception_to (both endpoints must be in brand scope).
        suppressed: dict[str, set[str]] = {tid: set() for tid in ag_edit_matches}
        uncertain_exc: dict[str, set[str]] = {tid: set() for tid in ag_edit_matches}
        for rel in sorted(ag.relations, key=lambda item: item.relation_id):
            if rel.relation != "exception_to":
                continue
            exc = ag_edit_matches.get(rel.from_term_id)
            base = ag_edit_matches.get(rel.to_term_id)
            if exc is None or base is None:
                continue
            if not exc.brand_in_scope or not base.brand_in_scope:
                continue
            if exc.match == "clear_match":
                suppressed[base.term_id].add(rel.relation_id)
            elif exc.match == "possible_match":
                uncertain_exc[base.term_id].add(rel.relation_id)

        for tid, item in ag_edit_matches.items():
            sup_ids = tuple(sorted(suppressed[tid]))
            unc_ids = tuple(sorted(uncertain_exc[tid]))
            if sup_ids or unc_ids:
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
                    reasons=item.reasons,
                    uncertain_dimensions=item.uncertain_dimensions,
                    effective_window=item.effective_window,
                    relation_ids=item.relation_ids,
                    relation_kinds=item.relation_kinds,
                    suppressed_by_exception_ids=sup_ids,
                    uncertain_exception_ids=unc_ids,
                    brand_in_scope=item.brand_in_scope,
                )
            local_matches[tid] = item

        # Apply EditingTerm contradicts (Decision #1: skip if either endpoint is out of scope).
        for rel in sorted(ag.relations, key=lambda item: item.relation_id):
            if rel.relation != "contradicts":
                continue
            left = local_matches.get(rel.from_term_id)
            right = local_matches.get(rel.to_term_id)
            if left is None or right is None:
                continue
            if not left.brand_in_scope or not right.brand_in_scope:
                continue
            if contradicts_is_conflict(left.match, right.match):
                edit_conflicts.append((left, right))

    inherited_ids = tuple(sorted(all_inherited_grant_ids))
    inherited_wins = tuple(all_inherited_windows)

    active_allows = [
        m
        for m in local_matches.values()
        if m.effect == "allow" and m.brand_in_scope and not m.suppressed_by_exception_ids
    ]
    active_prohibs = [
        m
        for m in local_matches.values()
        if m.effect == "prohibit" and m.brand_in_scope and not m.suppressed_by_exception_ids
    ]
    clear_allows = [m for m in active_allows if m.match == "clear_match"]
    possible_allows = [m for m in active_allows if m.match == "possible_match"]
    clear_prohibs = [m for m in active_prohibs if m.match == "clear_match"]
    possible_prohibs = [m for m in active_prohibs if m.match == "possible_match"]

    if edit_conflicts:
        items = [x for pair in edit_conflicts for x in pair]
        return EditCheckResult(
            edit,
            segment.start,
            segment.end,
            "CONFLICT",
            ("CONFLICTING_TERMS",),
            _sorted_provenance(items),
            inherited_ids,
            inherited_wins,
        )
    if clear_allows and clear_prohibs:
        return EditCheckResult(
            edit,
            segment.start,
            segment.end,
            "CONFLICT",
            ("CONFLICTING_TERMS",),
            _sorted_provenance(clear_allows + clear_prohibs),
            inherited_ids,
            inherited_wins,
        )
    if clear_prohibs and possible_allows:
        return EditCheckResult(
            edit,
            segment.start,
            segment.end,
            "CONFLICT",
            ("CONFLICTING_TERMS",),
            _sorted_provenance(clear_prohibs + possible_allows),
            inherited_ids,
            inherited_wins,
        )
    if clear_prohibs:
        return EditCheckResult(
            edit,
            segment.start,
            segment.end,
            "DENY",
            ("EXPLICIT_PROHIBITION",),
            _sorted_provenance(clear_prohibs),
            inherited_ids,
            inherited_wins,
        )
    if clear_allows and possible_prohibs:
        return EditCheckResult(
            edit,
            segment.start,
            segment.end,
            "UNKNOWN",
            ("UNCLEAR_TERM",),
            _sorted_provenance(clear_allows + possible_prohibs),
            inherited_ids,
            inherited_wins,
        )
    if clear_allows:
        return EditCheckResult(
            edit,
            segment.start,
            segment.end,
            "ALLOW",
            (),
            _sorted_provenance(clear_allows),
            inherited_ids,
            inherited_wins,
        )
    if possible_allows or possible_prohibs:
        items = possible_allows + possible_prohibs
        return EditCheckResult(
            edit,
            segment.start,
            segment.end,
            "UNKNOWN",
            _reason_for_possible(items),
            _sorted_provenance(items),
            inherited_ids,
            inherited_wins,
        )
    if _has_ownership_review(tuple(ownership_matches), context):
        review_own = [m for m in ownership_matches if m.match == "possible_match"]
        return EditCheckResult(
            edit,
            segment.start,
            segment.end,
            "UNKNOWN",
            ("OWNERSHIP_REVIEW",),
            _sorted_provenance(review_own),
            inherited_ids,
            inherited_wins,
        )
    return EditCheckResult(
        edit,
        segment.start,
        segment.end,
        "NONE",
        ("EDIT_NOT_GRANTED",),
        (),
        inherited_ids,
        inherited_wins,
    )


def _aggregate_outcome(states: list[AtomState]) -> Outcome:
    if any(s == "DENY" for s in states):
        return "NOT_PERMITTED"
    if any(s in ("CONFLICT", "UNKNOWN", "CONDITIONAL") for s in states):
        return "REQUIRES_REVIEW"
    if any(s == "NONE" for s in states):
        return "NOT_PERMITTED"
    if any(s == "EXPIRED" for s in states):
        return "EXPIRED"
    return "PERMITTED_UNDER_RECORDED_TERMS"


def _compute_covered_until(
    segments: tuple[DateSegment, ...],
    atoms: tuple[AtomTrace, ...],
) -> date | None:
    """Return end of unbroken prefix from request start where all territories are ALLOW."""
    states_by_seg: dict[tuple[date, date], list[AtomState]] = {}
    for atom in atoms:
        states_by_seg.setdefault((atom.start, atom.end), []).append(atom.state)

    covered: date | None = None
    for seg in segments:
        seg_states = states_by_seg.get((seg.start, seg.end), [])
        if seg_states and all(s == "ALLOW" for s in seg_states):
            covered = seg.end
        else:
            break
    return covered


def evaluate(request: UsageRequest, context: EvaluationContext) -> Decision:
    """Evaluate ``request`` deterministically against confirmed ``context``."""
    rights_version_ids = tuple(
        sorted({ag.rights_version_id for ag in context.agreements if ag.rights_version_id})
    )
    digest = inputs_hash(request, context)

    gate_codes = _evaluate_gates(request, context)
    if gate_codes:
        return Decision(
            outcome="REQUIRES_REVIEW",
            reason_codes=gate_codes,
            atoms=(),
            edit_checks=(),
            covered_until=None,
            rights_version_ids=rights_version_ids,
            inputs_hash=digest,
            engine_version=ENGINE_VERSION,
        )

    agreements_by_id: dict[str, AgreementInput] = {}
    terms_by_id: dict[str, TermRecord] = {}
    raw_windows_by_id: dict[str, TermWindow] = {}
    window_states_by_ag: dict[str, dict[str, ResolvedTermWindowState]] = {}

    for ag in sorted(context.agreements, key=lambda item: item.agreement_id):
        agreements_by_id[ag.agreement_id] = ag
        wstates, _ = resolve_agreement_windows(ag)
        window_states_by_ag[ag.agreement_id] = wstates
        for rec in ag.terms:
            terms_by_id[rec.term_id] = rec
            if isinstance(rec.term, UsageTerm):
                raw_windows_by_id[rec.term_id] = resolve_window(
                    rec.term.start, rec.term.end, ag.anchors
                )

    segments, usage_atoms = atomise_request(request, context)
    atom_traces = tuple(
        _evaluate_usage_atom(
            atom, request, context, agreements_by_id, terms_by_id, raw_windows_by_id
        )
        for atom in usage_atoms
    )

    edit_results = tuple(
        _evaluate_edit_segment(edit, seg, request, context, window_states_by_ag)
        for edit in sorted(request.edits)
        for seg in segments
    )

    all_states = [a.state for a in atom_traces] + [e.state for e in edit_results]
    outcome = _aggregate_outcome(all_states)
    all_reasons: set[ReasonCode] = set()
    for a in atom_traces:
        all_reasons.update(a.reason_codes)
    for e in edit_results:
        all_reasons.update(e.reason_codes)

    return Decision(
        outcome=outcome,
        reason_codes=tuple(sorted(all_reasons)),
        atoms=atom_traces,
        edit_checks=edit_results,
        covered_until=_compute_covered_until(segments, atom_traces),
        rights_version_ids=rights_version_ids,
        inputs_hash=digest,
        engine_version=ENGINE_VERSION,
    )
