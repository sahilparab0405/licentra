"""Blueprint Sec. 19 end-to-end table-driven rights-engine suite (M3-2, T11-A).

Covers all six required Sec. 19 groups through real ``evaluate()`` calls
(with selective ``explain()`` checks), asserting exact ``outcome``,
``(territory, start, end, state)`` atom traces, ``reason_codes``,
``edit_checks``, and ``covered_until``.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from types import MappingProxyType

import pytest

from app.rights_engine import territories as territories_mod
from app.rights_engine.dates import AnchorDates, ResolvedDate, TerminationSpec
from app.rights_engine.evaluate import AtomState, Decision, Outcome, ReasonCode, evaluate
from app.rights_engine.explain import explain
from app.rights_engine.matching import (
    AgreementInput,
    ApprovalRecord,
    EvaluationContext,
    RelationRecord,
    TermRecord,
    UsageRequest,
)
from app.rights_engine.types import (
    ApprovalTerm,
    Channels,
    EditingTerm,
    EditTypes,
    EndSpec,
    OwnershipTerm,
    Precondition,
    Scope,
    StartSpec,
    Territory,
    Text,
    UsageTerm,
    UsageTypes,
)

AtomSummary = tuple[str, date, date, AtomState]
EditSummary = tuple[str, date, date, AtomState]


def _req(
    *,
    brand_id: str = "brand-a",
    usage_type: str = "paid",
    channel: str = "instagram",
    territories: tuple[str, ...] | str = ("IN",),
    start: date = date(2027, 3, 1),
    end: date = date(2027, 3, 31),
    edits: tuple[str, ...] = (),
) -> UsageRequest:
    return UsageRequest(
        brand_id=brand_id,
        usage_type=usage_type,  # type: ignore[arg-type]
        channel=channel,  # type: ignore[arg-type]
        territories=territories,  # type: ignore[arg-type]
        start=start,
        end=end,
        edits=edits,  # type: ignore[arg-type]
    )


def _usage(
    *,
    effect: str = "grant",
    u_state: str = "stated",
    u_vals: tuple[str, ...] = ("paid",),
    c_state: str = "stated",
    c_vals: tuple[str, ...] = ("instagram",),
    t_state: str = "stated",
    t_mode: str | None = "include",
    t_codes: tuple[str, ...] = ("IN",),
    start: StartSpec | None = None,
    end: EndSpec | None = None,
    preconditions: tuple[Precondition, ...] = (),
) -> UsageTerm:
    return UsageTerm(
        category="usage",
        effect=effect,  # type: ignore[arg-type]
        scope=Scope(
            usage_types=UsageTypes(
                state=u_state,  # type: ignore[arg-type]
                values=() if u_state != "stated" else u_vals,  # type: ignore[arg-type]
            ),
            channels=Channels(
                state=c_state,  # type: ignore[arg-type]
                values=() if c_state != "stated" else c_vals,  # type: ignore[arg-type]
            ),
        ),
        territory=Territory(
            state=t_state,  # type: ignore[arg-type]
            mode=None if t_state != "stated" else t_mode,  # type: ignore[arg-type]
            codes=() if t_state != "stated" else t_codes,
        ),
        start=start or StartSpec(kind="fixed", on_date=date(2027, 1, 1)),
        end=end or EndSpec(kind="fixed", on_date=date(2027, 12, 31)),
        preconditions=preconditions,
    )


def _edit_term(
    *,
    effect: str = "allow",
    e_state: str = "stated",
    e_vals: tuple[str, ...] = ("crop",),
    u_vals: tuple[str, ...] = ("paid",),
    c_vals: tuple[str, ...] = ("instagram",),
) -> EditingTerm:
    return EditingTerm(
        category="editing",
        effect=effect,  # type: ignore[arg-type]
        edits=EditTypes(
            state=e_state,  # type: ignore[arg-type]
            values=() if e_state != "stated" else e_vals,  # type: ignore[arg-type]
        ),
        scope=Scope(
            usage_types=UsageTypes(state="stated", values=u_vals),  # type: ignore[arg-type]
            channels=Channels(state="stated", values=c_vals),  # type: ignore[arg-type]
        ),
    )


def _approval_term(
    *,
    approver_state: str = "stated",
    method_state: str = "stated",
) -> ApprovalTerm:
    return ApprovalTerm(
        category="approval",
        scope=Scope(
            usage_types=UsageTypes(state="stated", values=("paid",)),
            channels=Channels(state="stated", values=("instagram",)),
        ),
        approver=Text(
            state=approver_state,  # type: ignore[arg-type]
            value="Creator" if approver_state == "stated" else None,
        ),
        method=Text(
            state=method_state,  # type: ignore[arg-type]
            value="Written email" if method_state == "stated" else None,
        ),
    )


def _rec(
    tid: str,
    term: UsageTerm | EditingTerm | ApprovalTerm | OwnershipTerm,
    *,
    ag: str = "ag-1",
    rv: str = "rv-1",
    ev: tuple[str, ...] = ("ev-1",),
) -> TermRecord:
    return TermRecord(
        term_id=tid,
        term_key=f"key-{tid}",
        agreement_id=ag,
        rights_version_id=rv,
        payload_hash=f"hash-{tid}",
        term=term,
        evidence_refs=ev,
    )


def _ag(
    terms: tuple[TermRecord, ...] = (),
    *,
    ag_id: str = "ag-1",
    brand_id: str = "brand-a",
    rv_id: str | None = "rv-1",
    anchors: AnchorDates | None = None,
    termination: TerminationSpec | None = None,
    category_states: tuple[tuple[str, str], ...] = (),
    relations: tuple[RelationRecord, ...] = (),
) -> AgreementInput:
    return AgreementInput(
        agreement_id=ag_id,
        brand_id=brand_id,
        rights_version_id=rv_id,
        anchors=anchors if anchors is not None else AnchorDates(),
        termination=(
            termination if termination is not None else TerminationSpec(state="not_terminated")
        ),
        category_states=category_states,  # type: ignore[arg-type]
        terms=terms,
        relations=relations,
    )


@dataclass(frozen=True, slots=True)
class TableCase:
    id: str
    request: UsageRequest
    context_factory: Callable[[], EvaluationContext]
    expected_outcome: Outcome
    expected_reasons: tuple[ReasonCode, ...]
    expected_atoms: tuple[AtomSummary, ...] | None = None
    expected_edits: tuple[EditSummary, ...] | None = None
    expected_covered_until: date | None = None


def _assert_case(case: TableCase) -> Decision:
    decision = evaluate(case.request, case.context_factory())
    assert decision.outcome == case.expected_outcome, f"{case.id}: outcome"
    assert decision.reason_codes == case.expected_reasons, f"{case.id}: reasons"
    assert decision.covered_until == case.expected_covered_until, f"{case.id}: covered_until"
    if case.expected_atoms is not None:
        actual_atoms = tuple((a.territory, a.start, a.end, a.state) for a in decision.atoms)
        assert actual_atoms == case.expected_atoms, f"{case.id}: atoms"
    if case.expected_edits is not None:
        actual_edits = tuple((e.edit, e.start, e.end, e.state) for e in decision.edit_checks)
        assert actual_edits == case.expected_edits, f"{case.id}: edits"
    # Verify explain() stays aligned with evaluator outcome/reasons on every table row.
    exp = explain(decision, case.request)
    assert exp.outcome == decision.outcome
    assert tuple(sorted(r.code for r in exp.reason_explanations)) == decision.reason_codes
    return decision


# ---------------------------------------------------------------------------
# Group 1: Territory
# ---------------------------------------------------------------------------
_TERRITORY_CASES: tuple[TableCase, ...] = (
    TableCase(
        id="territory_full_match",
        request=_req(territories=("IN", "AE")),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage(t_codes=("IN", "AE"))),)),)
        ),
        expected_outcome="PERMITTED_UNDER_RECORDED_TERMS",
        expected_reasons=(),
        expected_atoms=(
            ("AE", date(2027, 3, 1), date(2027, 3, 31), "ALLOW"),
            ("IN", date(2027, 3, 1), date(2027, 3, 31), "ALLOW"),
        ),
        expected_covered_until=date(2027, 3, 31),
    ),
    TableCase(
        id="territory_one_missing",
        request=_req(territories=("IN", "AE")),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage(t_codes=("IN",))),)),)
        ),
        expected_outcome="NOT_PERMITTED",
        expected_reasons=("TERRITORY_NOT_GRANTED",),
        expected_atoms=(
            ("AE", date(2027, 3, 1), date(2027, 3, 31), "NONE"),
            ("IN", date(2027, 3, 1), date(2027, 3, 31), "ALLOW"),
        ),
        expected_covered_until=None,
    ),
    TableCase(
        id="territory_worldwide_except_allows_non_excluded",
        request=_req(territories=("IN", "AE")),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage(t_mode="worldwide_except", t_codes=("US",))),)),)
        ),
        expected_outcome="PERMITTED_UNDER_RECORDED_TERMS",
        expected_reasons=(),
        expected_atoms=(
            ("AE", date(2027, 3, 1), date(2027, 3, 31), "ALLOW"),
            ("IN", date(2027, 3, 1), date(2027, 3, 31), "ALLOW"),
        ),
        expected_covered_until=date(2027, 3, 31),
    ),
    TableCase(
        id="territory_worldwide_except_blocks_excluded",
        request=_req(territories="WORLDWIDE", start=date(2027, 3, 1), end=date(2027, 3, 1)),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage(t_mode="worldwide_except", t_codes=("US",))),)),)
        ),
        expected_outcome="NOT_PERMITTED",
        expected_reasons=("TERRITORY_NOT_GRANTED",),
        expected_covered_until=None,
    ),
    TableCase(
        id="territory_unstated",
        request=_req(territories=("IN",)),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage(t_state="unstated")),)),)
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("UNCLEAR_TERM",),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "UNKNOWN"),),
        expected_covered_until=None,
    ),
)


@pytest.mark.parametrize("case", _TERRITORY_CASES, ids=lambda c: c.id)
def test_sec19_territory_group(case: TableCase) -> None:
    _assert_case(case)


def test_sec19_territory_region_expansion(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        territories_mod,
        "REGION_EXPANSIONS",
        MappingProxyType({"GCC_SAMPLE": frozenset({"AE", "SA"})}),
    )
    case = TableCase(
        id="territory_region_expansion",
        request=_req(territories=("AE", "SA")),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage(t_mode="include", t_codes=("GCC_SAMPLE",))),)),)
        ),
        expected_outcome="PERMITTED_UNDER_RECORDED_TERMS",
        expected_reasons=(),
        expected_atoms=(
            ("AE", date(2027, 3, 1), date(2027, 3, 31), "ALLOW"),
            ("SA", date(2027, 3, 1), date(2027, 3, 31), "ALLOW"),
        ),
        expected_covered_until=date(2027, 3, 31),
    )
    _assert_case(case)


# ---------------------------------------------------------------------------
# Group 2: Dates
# ---------------------------------------------------------------------------
_DATE_CASES: tuple[TableCase, ...] = (
    TableCase(
        id="dates_exact_boundaries",
        request=_req(start=date(2027, 3, 1), end=date(2027, 3, 31)),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (
                        _rec(
                            "g1",
                            _usage(
                                start=StartSpec(kind="fixed", on_date=date(2027, 3, 1)),
                                end=EndSpec(kind="fixed", on_date=date(2027, 3, 31)),
                            ),
                        ),
                    )
                ),
            )
        ),
        expected_outcome="PERMITTED_UNDER_RECORDED_TERMS",
        expected_reasons=(),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "ALLOW"),),
        expected_covered_until=date(2027, 3, 31),
    ),
    TableCase(
        id="dates_ends_mid_request",
        request=_req(start=date(2027, 3, 1), end=date(2027, 3, 31)),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (
                        _rec(
                            "g1",
                            _usage(
                                start=StartSpec(kind="fixed", on_date=date(2027, 3, 1)),
                                end=EndSpec(kind="fixed", on_date=date(2027, 3, 15)),
                            ),
                        ),
                    )
                ),
            )
        ),
        expected_outcome="EXPIRED",
        expected_reasons=("LICENCE_ENDED",),
        expected_atoms=(
            ("IN", date(2027, 3, 1), date(2027, 3, 15), "ALLOW"),
            ("IN", date(2027, 3, 16), date(2027, 3, 31), "EXPIRED"),
        ),
        expected_covered_until=date(2027, 3, 15),
    ),
    TableCase(
        id="dates_starts_mid_request",
        request=_req(start=date(2027, 3, 1), end=date(2027, 3, 31)),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (
                        _rec(
                            "g1",
                            _usage(
                                start=StartSpec(kind="fixed", on_date=date(2027, 3, 16)),
                                end=EndSpec(kind="fixed", on_date=date(2027, 3, 31)),
                            ),
                        ),
                    )
                ),
            )
        ),
        expected_outcome="NOT_PERMITTED",
        expected_reasons=("NOT_YET_ACTIVE",),
        expected_atoms=(
            ("IN", date(2027, 3, 1), date(2027, 3, 15), "NONE"),
            ("IN", date(2027, 3, 16), date(2027, 3, 31), "ALLOW"),
        ),
        expected_covered_until=None,
    ),
    TableCase(
        id="dates_one_day_gap",
        request=_req(start=date(2027, 3, 1), end=date(2027, 3, 31)),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (
                        _rec(
                            "g1",
                            _usage(
                                start=StartSpec(kind="fixed", on_date=date(2027, 3, 1)),
                                end=EndSpec(kind="fixed", on_date=date(2027, 3, 10)),
                            ),
                        ),
                        _rec(
                            "g2",
                            _usage(
                                start=StartSpec(kind="fixed", on_date=date(2027, 3, 12)),
                                end=EndSpec(kind="fixed", on_date=date(2027, 3, 31)),
                            ),
                        ),
                    )
                ),
            )
        ),
        expected_outcome="EXPIRED",
        expected_reasons=("LICENCE_ENDED",),
        expected_atoms=(
            ("IN", date(2027, 3, 1), date(2027, 3, 10), "ALLOW"),
            ("IN", date(2027, 3, 11), date(2027, 3, 11), "EXPIRED"),
            ("IN", date(2027, 3, 12), date(2027, 3, 31), "ALLOW"),
        ),
        expected_covered_until=date(2027, 3, 10),
    ),
    TableCase(
        id="dates_adjacent_grants_no_gap",
        request=_req(start=date(2027, 3, 1), end=date(2027, 3, 31)),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (
                        _rec(
                            "g1",
                            _usage(
                                start=StartSpec(kind="fixed", on_date=date(2027, 3, 1)),
                                end=EndSpec(kind="fixed", on_date=date(2027, 3, 15)),
                            ),
                        ),
                        _rec(
                            "g2",
                            _usage(
                                start=StartSpec(kind="fixed", on_date=date(2027, 3, 16)),
                                end=EndSpec(kind="fixed", on_date=date(2027, 3, 31)),
                            ),
                        ),
                    )
                ),
            )
        ),
        expected_outcome="PERMITTED_UNDER_RECORDED_TERMS",
        expected_reasons=(),
        expected_atoms=(
            ("IN", date(2027, 3, 1), date(2027, 3, 15), "ALLOW"),
            ("IN", date(2027, 3, 16), date(2027, 3, 31), "ALLOW"),
        ),
        expected_covered_until=date(2027, 3, 31),
    ),
    TableCase(
        id="dates_leap_year_month_end_clamp",
        request=_req(start=date(2028, 1, 31), end=date(2028, 3, 1)),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (
                        _rec(
                            "g1",
                            _usage(
                                start=StartSpec(kind="anchor", anchor="signature"),
                                end=EndSpec(kind="duration", anchor="licence_start", months=1),
                            ),
                        ),
                    ),
                    anchors=AnchorDates(signature=date(2028, 1, 31)),
                ),
            )
        ),
        expected_outcome="EXPIRED",
        expected_reasons=("LICENCE_ENDED",),
        expected_atoms=(
            ("IN", date(2028, 1, 31), date(2028, 2, 29), "ALLOW"),
            ("IN", date(2028, 3, 1), date(2028, 3, 1), "EXPIRED"),
        ),
        expected_covered_until=date(2028, 2, 29),
    ),
    TableCase(
        id="dates_termination_mid_request",
        request=_req(start=date(2027, 3, 1), end=date(2027, 3, 31)),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (_rec("g1", _usage()),),
                    termination=TerminationSpec(state="confirmed", effective_on=date(2027, 3, 16)),
                ),
            )
        ),
        expected_outcome="EXPIRED",
        expected_reasons=("AGREEMENT_TERMINATED",),
        expected_atoms=(
            ("IN", date(2027, 3, 1), date(2027, 3, 15), "ALLOW"),
            ("IN", date(2027, 3, 16), date(2027, 3, 31), "EXPIRED"),
        ),
        expected_covered_until=date(2027, 3, 15),
    ),
    TableCase(
        id="dates_missing_anchor",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (
                        _rec(
                            "g1",
                            _usage(
                                start=StartSpec(kind="anchor", anchor="first_publication"),
                                end=EndSpec(kind="duration", anchor="licence_start", months=12),
                            ),
                        ),
                    ),
                    anchors=AnchorDates(),
                ),
            )
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("ANCHOR_DATE_MISSING",),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "UNKNOWN"),),
        expected_covered_until=None,
    ),
)


@pytest.mark.parametrize("case", _DATE_CASES, ids=lambda c: c.id)
def test_sec19_dates_group(case: TableCase) -> None:
    _assert_case(case)


# ---------------------------------------------------------------------------
# Group 3: Overlap
# ---------------------------------------------------------------------------
_OVERLAP_CASES: tuple[TableCase, ...] = (
    TableCase(
        id="overlap_two_grants_one_ends_earlier",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (
                        _rec(
                            "g1",
                            _usage(
                                start=StartSpec(kind="fixed", on_date=date(2027, 3, 1)),
                                end=EndSpec(kind="fixed", on_date=date(2027, 3, 15)),
                            ),
                        ),
                        _rec(
                            "g2",
                            _usage(
                                start=StartSpec(kind="fixed", on_date=date(2027, 3, 1)),
                                end=EndSpec(kind="fixed", on_date=date(2027, 3, 31)),
                            ),
                        ),
                    )
                ),
            )
        ),
        expected_outcome="PERMITTED_UNDER_RECORDED_TERMS",
        expected_reasons=(),
        expected_atoms=(
            ("IN", date(2027, 3, 1), date(2027, 3, 15), "ALLOW"),
            ("IN", date(2027, 3, 16), date(2027, 3, 31), "ALLOW"),
        ),
        expected_covered_until=date(2027, 3, 31),
    ),
    TableCase(
        id="overlap_grant_plus_prohibition_same_agreement",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage()), _rec("p1", _usage(effect="prohibition")))),)
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("CONFLICTING_TERMS",),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "CONFLICT"),),
        expected_covered_until=None,
    ),
    TableCase(
        id="overlap_clear_exception_suppresses_prohibition",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (_rec("p1", _usage(effect="prohibition")), _rec("g1", _usage(effect="grant"))),
                    relations=(
                        RelationRecord("r-exc", "ag-1", "rv-1", "exception_to", "g1", "p1"),
                    ),
                ),
            )
        ),
        expected_outcome="PERMITTED_UNDER_RECORDED_TERMS",
        expected_reasons=(),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "ALLOW"),),
        expected_covered_until=date(2027, 3, 31),
    ),
    TableCase(
        id="overlap_uncertain_exception_keeps_conflict",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (
                        _rec("p1", _usage(effect="prohibition")),
                        _rec("g1", _usage(effect="grant", c_state="unclear")),
                    ),
                    relations=(
                        RelationRecord("r-exc", "ag-1", "rv-1", "exception_to", "g1", "p1"),
                    ),
                ),
            )
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("CONFLICTING_TERMS",),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "CONFLICT"),),
        expected_covered_until=None,
    ),
    TableCase(
        id="overlap_replacement_mid_request_covered_by_new",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (
                        _rec("g-old", _usage()),
                        _rec(
                            "g-new",
                            _usage(
                                start=StartSpec(kind="fixed", on_date=date(2027, 3, 16)),
                                end=EndSpec(kind="fixed", on_date=date(2027, 3, 31)),
                            ),
                        ),
                    ),
                    relations=(
                        RelationRecord(
                            "r-rep",
                            "ag-1",
                            "rv-1",
                            "replaces",
                            "g-new",
                            "g-old",
                            effective_from=ResolvedDate(date(2027, 3, 16)),
                        ),
                    ),
                ),
            )
        ),
        expected_outcome="PERMITTED_UNDER_RECORDED_TERMS",
        expected_reasons=(),
        expected_atoms=(
            ("IN", date(2027, 3, 1), date(2027, 3, 15), "ALLOW"),
            ("IN", date(2027, 3, 16), date(2027, 3, 31), "ALLOW"),
        ),
        expected_covered_until=date(2027, 3, 31),
    ),
    TableCase(
        id="overlap_contradiction_disagrees",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (_rec("g1", _usage()), _rec("g2", _usage(t_codes=("AE",)))),
                    relations=(RelationRecord("r-con", "ag-1", "rv-1", "contradicts", "g1", "g2"),),
                ),
            )
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("CONFLICTING_TERMS",),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "CONFLICT"),),
        expected_covered_until=None,
    ),
    TableCase(
        id="overlap_cross_agreement_conflict",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag((_rec("g1", _usage(), ag="ag-1", rv="rv-1"),), ag_id="ag-1", rv_id="rv-1"),
                _ag(
                    (_rec("p2", _usage(effect="prohibition"), ag="ag-2", rv="rv-2"),),
                    ag_id="ag-2",
                    brand_id="brand-b",
                    rv_id="rv-2",
                ),
            )
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("CONFLICTING_TERMS",),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "CONFLICT"),),
        expected_covered_until=None,
    ),
)


@pytest.mark.parametrize("case", _OVERLAP_CASES, ids=lambda c: c.id)
def test_sec19_overlap_group(case: TableCase) -> None:
    _assert_case(case)


# ---------------------------------------------------------------------------
# Group 4: Uncertainty (unstated & unclear for every dimension + category + ownership)
# ---------------------------------------------------------------------------
_UNCERTAINTY_CASES: tuple[TableCase, ...] = (
    TableCase(
        id="uncertainty_usage_type_unstated",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage(u_state="unstated")),)),)
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("UNCLEAR_TERM",),
    ),
    TableCase(
        id="uncertainty_usage_type_unclear",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage(u_state="unclear")),)),)
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("UNCLEAR_TERM",),
    ),
    TableCase(
        id="uncertainty_channel_unstated",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage(c_state="unstated")),)),)
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("UNCLEAR_TERM",),
    ),
    TableCase(
        id="uncertainty_channel_unclear",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage(c_state="unclear")),)),)
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("UNCLEAR_TERM",),
    ),
    TableCase(
        id="uncertainty_territory_unstated",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage(t_state="unstated")),)),)
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("UNCLEAR_TERM",),
    ),
    TableCase(
        id="uncertainty_territory_unclear",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage(t_state="unclear")),)),)
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("UNCLEAR_TERM",),
    ),
    TableCase(
        id="uncertainty_start_unstated",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage(start=StartSpec(kind="unstated"))),)),)
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("UNCLEAR_TERM",),
    ),
    TableCase(
        id="uncertainty_start_unclear",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage(start=StartSpec(kind="unclear"))),)),)
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("UNCLEAR_TERM",),
    ),
    TableCase(
        id="uncertainty_end_unstated",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage(end=EndSpec(kind="unstated"))),)),)
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("UNCLEAR_TERM",),
    ),
    TableCase(
        id="uncertainty_end_unclear",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage(end=EndSpec(kind="unclear"))),)),)
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("UNCLEAR_TERM",),
    ),
    TableCase(
        id="uncertainty_approver_unstated_with_clear_grant",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag((_rec("g1", _usage()), _rec("a1", _approval_term(approver_state="unstated")))),
            )
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("UNCLEAR_TERM",),
    ),
    TableCase(
        id="uncertainty_approver_unclear_with_clear_grant",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag((_rec("g1", _usage()), _rec("a1", _approval_term(approver_state="unclear")))),
            )
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("UNCLEAR_TERM",),
    ),
    TableCase(
        id="uncertainty_method_unstated_with_clear_grant",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag((_rec("g1", _usage()), _rec("a1", _approval_term(method_state="unstated")))),
            )
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("UNCLEAR_TERM",),
    ),
    TableCase(
        id="uncertainty_method_unclear_with_clear_grant",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag((_rec("g1", _usage()), _rec("a1", _approval_term(method_state="unclear")))),
            )
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("UNCLEAR_TERM",),
    ),
    TableCase(
        id="uncertainty_edits_unstated",
        request=_req(edits=("crop",)),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage()), _rec("e1", _edit_term(e_state="unstated")))),)
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("UNCLEAR_TERM",),
        expected_edits=(("crop", date(2027, 3, 1), date(2027, 3, 31), "UNKNOWN"),),
        expected_covered_until=date(2027, 3, 31),
    ),
    TableCase(
        id="uncertainty_edits_unclear",
        request=_req(edits=("crop",)),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage()), _rec("e1", _edit_term(e_state="unclear")))),)
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("UNCLEAR_TERM",),
        expected_edits=(("crop", date(2027, 3, 1), date(2027, 3, 31), "UNKNOWN"),),
        expected_covered_until=date(2027, 3, 31),
    ),
    TableCase(
        id="uncertainty_category_usage_unclear",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag(category_states=(("usage", "unclear"),)),)
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("CATEGORY_UNCLEAR",),
    ),
    TableCase(
        id="uncertainty_ownership_category_unclear",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag(category_states=(("ownership", "unclear"),)),)
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("OWNERSHIP_REVIEW",),
    ),
    TableCase(
        id="uncertainty_ownership_assigned_to_brand",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (
                        _rec(
                            "o1",
                            OwnershipTerm(
                                category="ownership",
                                kind="assigned_to_brand",
                                details=Text(state="stated", value="Assigned"),
                            ),
                        ),
                    )
                ),
            )
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("OWNERSHIP_REVIEW",),
    ),
    TableCase(
        id="uncertainty_ownership_joint",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (
                        _rec(
                            "o1",
                            OwnershipTerm(
                                category="ownership",
                                kind="joint",
                                details=Text(state="stated", value="Joint"),
                            ),
                        ),
                    )
                ),
            )
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("OWNERSHIP_REVIEW",),
    ),
    TableCase(
        id="uncertainty_ownership_unclear",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (
                        _rec(
                            "o1",
                            OwnershipTerm(
                                category="ownership",
                                kind="unclear",
                                details=Text(state="unclear"),
                            ),
                        ),
                    )
                ),
            )
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("OWNERSHIP_REVIEW",),
    ),
)


@pytest.mark.parametrize("case", _UNCERTAINTY_CASES, ids=lambda c: c.id)
def test_sec19_uncertainty_group(case: TableCase) -> None:
    _assert_case(case)


# ---------------------------------------------------------------------------
# Group 5: Conditions
# ---------------------------------------------------------------------------
_CONDITION_CASES: tuple[TableCase, ...] = (
    TableCase(
        id="conditions_approval_missing",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (_rec("g1", _usage()), _rec("a1", _approval_term())),
                ),
            )
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("PRECONDITION_UNMET",),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "CONDITIONAL"),),
        expected_covered_until=None,
    ),
    TableCase(
        id="conditions_approval_valid_full_range",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (_rec("g1", _usage()), _rec("a1", _approval_term())),
                ),
            ),
            approvals=(
                ApprovalRecord(
                    "ap1", "key-a1", "hash-a1", "met", date(2027, 3, 1), date(2027, 3, 31)
                ),
            ),
        ),
        expected_outcome="PERMITTED_UNDER_RECORDED_TERMS",
        expected_reasons=(),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "ALLOW"),),
        expected_covered_until=date(2027, 3, 31),
    ),
    TableCase(
        id="conditions_approval_expiring_mid_request",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (_rec("g1", _usage()), _rec("a1", _approval_term())),
                ),
            ),
            approvals=(
                ApprovalRecord(
                    "ap1", "key-a1", "hash-a1", "met", date(2027, 3, 1), date(2027, 3, 15)
                ),
            ),
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("PRECONDITION_UNMET",),
        expected_atoms=(
            ("IN", date(2027, 3, 1), date(2027, 3, 15), "ALLOW"),
            ("IN", date(2027, 3, 16), date(2027, 3, 31), "CONDITIONAL"),
        ),
        expected_covered_until=date(2027, 3, 15),
    ),
    TableCase(
        id="conditions_approval_revoked_mid_request",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (_rec("g1", _usage()), _rec("a1", _approval_term())),
                ),
            ),
            approvals=(
                ApprovalRecord(
                    "ap1", "key-a1", "hash-a1", "met", date(2027, 3, 1), date(2027, 3, 31)
                ),
                ApprovalRecord(
                    "ap2", "key-a1", "hash-a1", "revoked", date(2027, 3, 10), date(2027, 3, 12)
                ),
            ),
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("PRECONDITION_UNMET",),
        expected_atoms=(
            ("IN", date(2027, 3, 1), date(2027, 3, 9), "ALLOW"),
            ("IN", date(2027, 3, 10), date(2027, 3, 12), "CONDITIONAL"),
            ("IN", date(2027, 3, 13), date(2027, 3, 31), "ALLOW"),
        ),
        expected_covered_until=date(2027, 3, 9),
    ),
    TableCase(
        id="conditions_approval_mismatched_payload_hash",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (_rec("g1", _usage()), _rec("a1", _approval_term())),
                ),
            ),
            approvals=(
                ApprovalRecord(
                    "ap1", "key-a1", "stale-hash", "met", date(2027, 3, 1), date(2027, 3, 31)
                ),
            ),
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("PRECONDITION_UNMET",),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "CONDITIONAL"),),
        expected_covered_until=None,
    ),
    TableCase(
        id="conditions_one_of_two_grants_satisfied",
        request=_req(),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (
                        _rec(
                            "g1",
                            _usage(
                                preconditions=(Precondition(kind="payment", description="Paid"),)
                            ),
                        ),
                        _rec(
                            "g2",
                            _usage(
                                preconditions=(
                                    Precondition(kind="approval", description="Sign-off"),
                                )
                            ),
                        ),
                    )
                ),
            ),
            approvals=(
                ApprovalRecord(
                    "ap1", "key-g1", "hash-g1", "met", date(2027, 3, 1), date(2027, 3, 31)
                ),
            ),
        ),
        expected_outcome="PERMITTED_UNDER_RECORDED_TERMS",
        expected_reasons=(),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "ALLOW"),),
        expected_covered_until=date(2027, 3, 31),
    ),
)


@pytest.mark.parametrize("case", _CONDITION_CASES, ids=lambda c: c.id)
def test_sec19_conditions_group(case: TableCase) -> None:
    _assert_case(case)


# ---------------------------------------------------------------------------
# Group 6: Edits and brand
# ---------------------------------------------------------------------------
_EDITS_BRAND_CASES: tuple[TableCase, ...] = (
    TableCase(
        id="edits_allowed",
        request=_req(edits=("crop",)),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (_rec("g1", _usage()), _rec("e1", _edit_term(effect="allow"))),
                ),
            )
        ),
        expected_outcome="PERMITTED_UNDER_RECORDED_TERMS",
        expected_reasons=(),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "ALLOW"),),
        expected_edits=(("crop", date(2027, 3, 1), date(2027, 3, 31), "ALLOW"),),
        expected_covered_until=date(2027, 3, 31),
    ),
    TableCase(
        id="edits_prohibited_preserves_usage_coverage",
        request=_req(edits=("crop",)),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (_rec("g1", _usage()), _rec("e1", _edit_term(effect="prohibit"))),
                ),
            )
        ),
        expected_outcome="NOT_PERMITTED",
        expected_reasons=("EXPLICIT_PROHIBITION",),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "ALLOW"),),
        expected_edits=(("crop", date(2027, 3, 1), date(2027, 3, 31), "DENY"),),
        expected_covered_until=date(2027, 3, 31),
    ),
    TableCase(
        id="edits_silent_returns_edit_not_granted",
        request=_req(edits=("crop",)),
        context_factory=lambda: EvaluationContext(agreements=(_ag((_rec("g1", _usage()),)),)),
        expected_outcome="NOT_PERMITTED",
        expected_reasons=("EDIT_NOT_GRANTED",),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "ALLOW"),),
        expected_edits=(("crop", date(2027, 3, 1), date(2027, 3, 31), "NONE"),),
        expected_covered_until=date(2027, 3, 31),
    ),
    TableCase(
        id="brand_wrong_brand",
        request=_req(brand_id="brand-b"),
        context_factory=lambda: EvaluationContext(
            agreements=(_ag((_rec("g1", _usage()),), brand_id="brand-a"),)
        ),
        expected_outcome="NOT_PERMITTED",
        expected_reasons=("BRAND_NOT_LICENSED",),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "NONE"),),
        expected_covered_until=None,
    ),
    TableCase(
        id="brand_other_brand_usage_prohibition_conflicts",
        request=_req(brand_id="brand-a"),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (_rec("g1", _usage(), ag="ag-1", rv="rv-1"),),
                    ag_id="ag-1",
                    brand_id="brand-a",
                    rv_id="rv-1",
                ),
                _ag(
                    (_rec("p2", _usage(effect="prohibition"), ag="ag-2", rv="rv-2"),),
                    ag_id="ag-2",
                    brand_id="brand-b",
                    rv_id="rv-2",
                ),
            )
        ),
        expected_outcome="REQUIRES_REVIEW",
        expected_reasons=("CONFLICTING_TERMS",),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "CONFLICT"),),
        expected_covered_until=None,
    ),
    TableCase(
        id="brand_other_brand_edit_prohibit_enforced",
        request=_req(brand_id="brand-a", edits=("crop",)),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (_rec("g1", _usage(), ag="ag-1", rv="rv-1"),),
                    ag_id="ag-1",
                    brand_id="brand-a",
                    rv_id="rv-1",
                ),
                _ag(
                    (
                        _rec("gb", _usage(), ag="ag-2", rv="rv-2"),
                        _rec("epb", _edit_term(effect="prohibit"), ag="ag-2", rv="rv-2"),
                    ),
                    ag_id="ag-2",
                    brand_id="brand-b",
                    rv_id="rv-2",
                ),
            )
        ),
        expected_outcome="NOT_PERMITTED",
        expected_reasons=("EXPLICIT_PROHIBITION",),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "ALLOW"),),
        expected_edits=(("crop", date(2027, 3, 1), date(2027, 3, 31), "DENY"),),
        expected_covered_until=date(2027, 3, 31),
    ),
    TableCase(
        id="brand_other_brand_edit_allow_ignored",
        request=_req(brand_id="brand-a", edits=("crop",)),
        context_factory=lambda: EvaluationContext(
            agreements=(
                _ag(
                    (_rec("g1", _usage(), ag="ag-1", rv="rv-1"),),
                    ag_id="ag-1",
                    brand_id="brand-a",
                    rv_id="rv-1",
                ),
                _ag(
                    (
                        _rec("gb", _usage(), ag="ag-2", rv="rv-2"),
                        _rec("eab", _edit_term(effect="allow"), ag="ag-2", rv="rv-2"),
                    ),
                    ag_id="ag-2",
                    brand_id="brand-b",
                    rv_id="rv-2",
                ),
            )
        ),
        expected_outcome="NOT_PERMITTED",
        expected_reasons=("EDIT_NOT_GRANTED",),
        expected_atoms=(("IN", date(2027, 3, 1), date(2027, 3, 31), "ALLOW"),),
        expected_edits=(("crop", date(2027, 3, 1), date(2027, 3, 31), "NONE"),),
        expected_covered_until=date(2027, 3, 31),
    ),
)


@pytest.mark.parametrize("case", _EDITS_BRAND_CASES, ids=lambda c: c.id)
def test_sec19_edits_and_brand_group(case: TableCase) -> None:
    _assert_case(case)
