"""Hypothesis property-based tests for the pure rights engine (M3-3, T11-B).

Implements all seven Blueprint Sec. 19 rights-engine properties with a
deterministic ``ci`` profile (``max_examples=500``, ``derandomize=True``,
``deadline=None``, ``database=None``, ``print_blob=True``).
"""

import json
import os
from dataclasses import asdict
from datetime import date, timedelta
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.rights_engine.dates import (
    AnchorDates,
    ResolvedDate,
    TerminationSpec,
    TerminationState,
    UnresolvedDate,
)
from app.rights_engine.evaluate import evaluate
from app.rights_engine.explain import explain
from app.rights_engine.matching import (
    AgreementInput,
    ApprovalRecord,
    EvaluationContext,
    RelationRecord,
    TermRecord,
    UsageAtom,
    UsageRequest,
    match_atom,
)
from app.rights_engine.territories import TerritoryMode
from app.rights_engine.types import (
    Anchor,
    ApprovalTerm,
    Channel,
    Channels,
    ChannelValue,
    DimState,
    EditingTerm,
    EditType,
    EditTypes,
    EndAnchor,
    EndKind,
    EndSpec,
    OwnershipKind,
    OwnershipTerm,
    Precondition,
    Scope,
    StartKind,
    StartSpec,
    Territory,
    Text,
    UsageTerm,
    UsageType,
    UsageTypes,
)

settings.register_profile(
    "ci",
    max_examples=500,
    derandomize=True,
    deadline=None,
    database=None,
    print_blob=True,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile(os.getenv("HYPOTHESIS_PROFILE", "ci"))

_BRANDS = ("brand-a", "brand-b")
_USAGE_TYPES: tuple[UsageType, ...] = ("organic", "paid", "whitelisted")
_CHANNELS: tuple[Channel, ...] = ("instagram", "facebook", "tiktok", "youtube", "website", "other")
_CHANNEL_VALUES: tuple[ChannelValue, ...] = (*_CHANNELS, "all")
_EDITS: tuple[EditType, ...] = ("crop", "caption", "cutdown", "audio", "ai_modify")
_TERRITORIES = ("IN", "AE", "US", "GB", "DE")
_DIM_STATES: tuple[DimState, ...] = ("stated", "stated", "stated", "unstated", "unclear")
_NON_STATED: tuple[DimState, ...] = ("unstated", "unclear")
_DIM_STATES_BAL: tuple[DimState, ...] = ("stated", "unstated", "unclear")
_DIM_STATES_EDIT: tuple[DimState, ...] = ("stated", "stated", "unstated", "unclear")
_TERR_MODES: tuple[TerritoryMode, ...] = ("include", "worldwide_except")
_ANCHORS: tuple[Anchor, ...] = ("signature", "delivery", "first_publication", "campaign_end")
_END_ANCHORS: tuple[EndAnchor, ...] = (*_ANCHORS, "licence_start")
_START_KINDS: tuple[StartKind, ...] = ("fixed", "fixed", "anchor", "unstated", "unclear")
_END_KINDS: tuple[EndKind, ...] = ("fixed", "fixed", "duration", "perpetual", "unstated", "unclear")
_TERM_STATES: tuple[TerminationState, ...] = (
    "not_terminated",
    "not_terminated",
    "not_terminated",
    "confirmed",
    "unresolved",
)
_OWN_KINDS: tuple[OwnershipKind, ...] = ("creator_retains", "assigned_to_brand", "joint", "unclear")
_BASE_DATE = date(2027, 1, 1)


def _date_st(min_offset: int = 0, max_offset: int = 120) -> st.SearchStrategy[date]:
    return st.integers(min_value=min_offset, max_value=max_offset).map(
        lambda d: _BASE_DATE + timedelta(days=d)
    )


def _date_range_st(
    min_offset: int = 0,
    max_offset: int = 90,
    max_span: int = 20,
) -> st.SearchStrategy[tuple[date, date]]:
    return st.tuples(
        st.integers(min_value=min_offset, max_value=max_offset),
        st.integers(min_value=0, max_value=max_span),
    ).map(
        lambda pair: (
            _BASE_DATE + timedelta(days=pair[0]),
            _BASE_DATE + timedelta(days=pair[0] + pair[1]),
        )
    )


@st.composite
def _usage_types_dim_st(draw: st.DrawFn) -> UsageTypes:
    state = draw(st.sampled_from(_DIM_STATES))
    if state != "stated":
        return UsageTypes(state=state)
    vals = tuple(draw(st.lists(st.sampled_from(_USAGE_TYPES), min_size=1, max_size=3, unique=True)))
    return UsageTypes(state="stated", values=vals)


@st.composite
def _channels_dim_st(draw: st.DrawFn) -> Channels:
    state = draw(st.sampled_from(_DIM_STATES))
    if state != "stated":
        return Channels(state=state)
    vals = tuple(
        draw(st.lists(st.sampled_from(_CHANNEL_VALUES), min_size=1, max_size=3, unique=True))
    )
    return Channels(state="stated", values=vals)


@st.composite
def _territory_dim_st(draw: st.DrawFn) -> Territory:
    state = draw(st.sampled_from(_DIM_STATES))
    if state != "stated":
        return Territory(state=state)
    mode = draw(st.sampled_from(_TERR_MODES))
    if mode == "include":
        codes = tuple(
            draw(st.lists(st.sampled_from(_TERRITORIES), min_size=1, max_size=3, unique=True))
        )
    else:
        codes = tuple(
            draw(st.lists(st.sampled_from(_TERRITORIES), min_size=0, max_size=2, unique=True))
        )
    return Territory(state="stated", mode=mode, codes=codes)


@st.composite
def _start_spec_st(draw: st.DrawFn) -> StartSpec:
    kind = draw(st.sampled_from(_START_KINDS))
    if kind == "fixed":
        return StartSpec(kind="fixed", on_date=draw(_date_st(0, 60)))
    if kind == "anchor":
        anchor = draw(st.sampled_from(_ANCHORS))
        return StartSpec(
            kind="anchor",
            anchor=anchor,
            months=draw(st.integers(0, 2)),
            days=draw(st.integers(0, 5)),
        )
    return StartSpec(kind=kind)


@st.composite
def _end_spec_st(draw: st.DrawFn) -> EndSpec:
    kind = draw(st.sampled_from(_END_KINDS))
    if kind == "fixed":
        return EndSpec(kind="fixed", on_date=draw(_date_st(30, 120)))
    if kind == "duration":
        anchor = draw(st.sampled_from(_END_ANCHORS))
        months = draw(st.integers(0, 3))
        days = draw(st.integers(1 if months == 0 else 0, 10))
        return EndSpec(kind="duration", anchor=anchor, months=months, days=days)
    return EndSpec(kind=kind)


@st.composite
def _usage_term_st(draw: st.DrawFn, *, effect: str | None = None) -> UsageTerm:
    eff = effect if effect is not None else draw(st.sampled_from(("grant", "grant", "prohibition")))
    has_pre = draw(st.booleans())
    preconditions = (Precondition(kind="payment", description="Invoice paid"),) if has_pre else ()
    return UsageTerm(
        category="usage",
        effect=eff,  # type: ignore[arg-type]
        scope=Scope(usage_types=draw(_usage_types_dim_st()), channels=draw(_channels_dim_st())),
        territory=draw(_territory_dim_st()),
        start=draw(_start_spec_st()),
        end=draw(_end_spec_st()),
        preconditions=preconditions,
    )


@st.composite
def _uncertain_usage_term_st(draw: st.DrawFn) -> UsageTerm:
    dim = draw(st.sampled_from(("usage", "channel", "territory", "start", "end")))
    state = draw(st.sampled_from(_NON_STATED))
    date_kind: StartKind = "unstated" if state == "unstated" else "unclear"
    end_kind: EndKind = "unstated" if state == "unstated" else "unclear"
    eff = draw(st.sampled_from(("grant", "prohibition")))
    return UsageTerm(
        category="usage",
        effect=eff,  # type: ignore[arg-type]
        scope=Scope(
            usage_types=UsageTypes(state=state)
            if dim == "usage"
            else UsageTypes(state="stated", values=("paid",)),
            channels=Channels(state=state)
            if dim == "channel"
            else Channels(state="stated", values=("instagram",)),
        ),
        territory=(
            Territory(state=state)
            if dim == "territory"
            else Territory(state="stated", mode="include", codes=("IN",))
        ),
        start=StartSpec(kind=date_kind)
        if dim == "start"
        else StartSpec(kind="fixed", on_date=_BASE_DATE),
        end=(
            EndSpec(kind=end_kind)
            if dim == "end"
            else EndSpec(kind="fixed", on_date=_BASE_DATE + timedelta(days=120))
        ),
    )


@st.composite
def _editing_term_st(draw: st.DrawFn) -> EditingTerm:
    eff = draw(st.sampled_from(("allow", "prohibit")))
    state = draw(st.sampled_from(_DIM_STATES_EDIT))
    vals = (
        tuple(draw(st.lists(st.sampled_from(_EDITS), min_size=1, max_size=2, unique=True)))
        if state == "stated"
        else ()
    )
    return EditingTerm(
        category="editing",
        effect=eff,  # type: ignore[arg-type]
        edits=EditTypes(state=state, values=vals),
        scope=Scope(usage_types=draw(_usage_types_dim_st()), channels=draw(_channels_dim_st())),
    )


@st.composite
def _approval_term_st(draw: st.DrawFn) -> ApprovalTerm:
    ap_state = draw(st.sampled_from(_DIM_STATES_BAL))
    me_state = draw(st.sampled_from(_DIM_STATES_BAL))
    return ApprovalTerm(
        category="approval",
        scope=Scope(usage_types=draw(_usage_types_dim_st()), channels=draw(_channels_dim_st())),
        approver=Text(state=ap_state, value="Creator" if ap_state == "stated" else None),
        method=Text(state=me_state, value="Email" if me_state == "stated" else None),
    )


@st.composite
def _request_st(draw: st.DrawFn, *, max_territories: int = 4) -> UsageRequest:
    start, end = draw(_date_range_st(10, 80, 15))
    territories = tuple(
        draw(
            st.lists(
                st.sampled_from(_TERRITORIES), min_size=1, max_size=max_territories, unique=True
            )
        )
    )
    edits = tuple(draw(st.lists(st.sampled_from(_EDITS), min_size=0, max_size=2, unique=True)))
    return UsageRequest(
        brand_id=draw(st.sampled_from(_BRANDS)),
        usage_type=draw(st.sampled_from(_USAGE_TYPES)),
        channel=draw(st.sampled_from(_CHANNELS)),
        territories=territories,
        start=start,
        end=end,
        edits=edits,
    )


@st.composite
def _agreement_st(
    draw: st.DrawFn,
    ag_idx: int,
    *,
    allow_relations: bool,
    force_published: bool = False,
    allow_unreviewed: bool = True,
) -> AgreementInput:
    ag_id = f"ag-{ag_idx}"
    brand_id = draw(st.sampled_from(_BRANDS))
    rv_id = f"rv-{ag_idx}" if (force_published or draw(st.integers(1, 10)) > 1) else None
    if rv_id is None:
        return AgreementInput(agreement_id=ag_id, brand_id=brand_id, rights_version_id=None)

    unreviewed = allow_unreviewed and (draw(st.integers(1, 12)) == 1)
    anchors = AnchorDates(
        signature=draw(st.one_of(st.none(), _date_st(0, 30))),
        delivery=draw(st.one_of(st.none(), _date_st(0, 40))),
        first_publication=draw(st.one_of(st.none(), _date_st(0, 50))),
        campaign_end=draw(st.one_of(st.none(), _date_st(30, 100))),
    )
    t_state = draw(st.sampled_from(_TERM_STATES))
    termination = (
        TerminationSpec(state="confirmed", effective_on=draw(_date_st(20, 110)))
        if t_state == "confirmed"
        else TerminationSpec(state=t_state)
    )

    n_usage = draw(st.integers(0, 3))
    terms: list[TermRecord] = []
    usage_records: list[TermRecord] = []
    for t_idx in range(n_usage):
        tid = f"u-{ag_idx}-{t_idx}"
        rec = TermRecord(
            term_id=tid,
            term_key=f"k-{tid}",
            agreement_id=ag_id,
            rights_version_id=rv_id,
            payload_hash=f"h-{tid}",
            term=draw(_usage_term_st()),
            evidence_refs=(f"ev-{tid}",),
        )
        terms.append(rec)
        usage_records.append(rec)

    if draw(st.booleans()):
        eid = f"e-{ag_idx}"
        terms.append(
            TermRecord(
                term_id=eid,
                term_key=f"k-{eid}",
                agreement_id=ag_id,
                rights_version_id=rv_id,
                payload_hash=f"h-{eid}",
                term=draw(_editing_term_st()),
                evidence_refs=(f"ev-{eid}",),
            )
        )
    if draw(st.integers(1, 3)) == 1:
        aid = f"a-{ag_idx}"
        terms.append(
            TermRecord(
                term_id=aid,
                term_key=f"k-{aid}",
                agreement_id=ag_id,
                rights_version_id=rv_id,
                payload_hash=f"h-{aid}",
                term=draw(_approval_term_st()),
                evidence_refs=(f"ev-{aid}",),
            )
        )
    if draw(st.integers(1, 5)) == 1:
        oid = f"o-{ag_idx}"
        okind = draw(st.sampled_from(_OWN_KINDS))
        terms.append(
            TermRecord(
                term_id=oid,
                term_key=f"k-{oid}",
                agreement_id=ag_id,
                rights_version_id=rv_id,
                payload_hash=f"h-{oid}",
                term=OwnershipTerm(
                    category="ownership",
                    kind=okind,
                    details=Text(state="stated", value="Ownership clause"),
                ),
                evidence_refs=(f"ev-{oid}",),
            )
        )

    # Generate valid acyclic relations (always oriented from higher index -> lower index).
    relations: list[RelationRecord] = []
    if allow_relations and len(usage_records) >= 2 and draw(st.booleans()):
        hi = draw(st.integers(1, len(usage_records) - 1))
        lo = draw(st.integers(0, hi - 1))
        src = usage_records[hi]
        dst = usage_records[lo]
        assert isinstance(src.term, UsageTerm) and isinstance(dst.term, UsageTerm)
        rel_choices: list[str] = ["replaces", "contradicts"]
        if src.term.effect != dst.term.effect:
            rel_choices.append("exception_to")
        rel_kind = draw(st.sampled_from(rel_choices))
        eff_from: ResolvedDate | UnresolvedDate | None = None
        if rel_kind == "replaces":
            eff_choice = draw(st.sampled_from(("default", "resolved", "unresolved")))
            if eff_choice == "resolved":
                eff_from = ResolvedDate(draw(_date_st(10, 100)))
            elif eff_choice == "unresolved":
                eff_from = UnresolvedDate(reason="UNCLEAR_TERM")
        relations.append(
            RelationRecord(
                relation_id=f"rel-{ag_idx}-0",
                agreement_id=ag_id,
                rights_version_id=rv_id,
                relation=rel_kind,  # type: ignore[arg-type]
                from_term_id=src.term_id,
                to_term_id=dst.term_id,
                effective_from=eff_from,
            )
        )

    return AgreementInput(
        agreement_id=ag_id,
        brand_id=brand_id,
        rights_version_id=rv_id,
        has_unreviewed_document=unreviewed,
        anchors=anchors,
        termination=termination,
        terms=tuple(terms),
        relations=tuple(relations),
    )


@st.composite
def _context_st(
    draw: st.DrawFn,
    *,
    allow_relations: bool = True,
    force_published: bool = False,
    allow_unreviewed: bool = True,
    require_grant: bool = False,
    min_agreements: int = 1,
    max_agreements: int = 2,
) -> EvaluationContext:
    n_ag = draw(st.integers(min_agreements, max_agreements))
    agreements = list(
        draw(
            _agreement_st(
                i,
                allow_relations=allow_relations,
                force_published=force_published,
                allow_unreviewed=allow_unreviewed,
            )
        )
        for i in range(n_ag)
    )
    if require_grant and not any(
        isinstance(t.term, UsageTerm) and t.term.effect == "grant"
        for ag in agreements
        for t in ag.terms
    ):
        ag0 = agreements[0]
        assert ag0.rights_version_id is not None
        grant_rec = TermRecord(
            term_id="u-0-req-grant",
            term_key="k-u-0-req-grant",
            agreement_id=ag0.agreement_id,
            rights_version_id=ag0.rights_version_id,
            payload_hash="h-u-0-req-grant",
            term=draw(_usage_term_st(effect="grant")),
            evidence_refs=("ev-u-0-req-grant",),
        )
        agreements[0] = AgreementInput(
            agreement_id=ag0.agreement_id,
            brand_id=ag0.brand_id,
            rights_version_id=ag0.rights_version_id,
            has_unreviewed_document=ag0.has_unreviewed_document,
            anchors=ag0.anchors,
            termination=ag0.termination,
            category_states=ag0.category_states,
            terms=(*ag0.terms, grant_rec),
            relations=ag0.relations,
        )
    all_terms = [t for ag in agreements for t in ag.terms]
    approvals: list[ApprovalRecord] = []
    if all_terms:
        n_ap = draw(st.integers(0, 3))
        for idx in range(n_ap):
            target = draw(st.sampled_from(all_terms))
            v_from, v_to = draw(_date_range_st(0, 90, 30))
            approvals.append(
                ApprovalRecord(
                    approval_id=f"ap-{idx}",
                    term_key=target.term_key,
                    payload_hash=target.payload_hash,
                    status=draw(st.sampled_from(("met", "met", "revoked"))),
                    valid_from=v_from,
                    valid_to=v_to,
                )
            )
    return EvaluationContext(agreements=tuple(agreements), approvals=tuple(approvals))


def _covering_territory_dim(
    draw: st.DrawFn,
    req_territories: tuple[str, ...],
) -> Territory:
    if draw(st.booleans()):
        extra = [t for t in _TERRITORIES if t not in req_territories]
        picked_extra = (
            draw(st.lists(st.sampled_from(extra), min_size=0, max_size=len(extra), unique=True))
            if extra
            else []
        )
        codes = tuple(req_territories) + tuple(picked_extra)
        return Territory(state="stated", mode="include", codes=codes)
    outside = [t for t in _TERRITORIES if t not in req_territories]
    excluded = (
        tuple(
            draw(st.lists(st.sampled_from(outside), min_size=0, max_size=len(outside), unique=True))
        )
        if outside
        else ()
    )
    return Territory(state="stated", mode="worldwide_except", codes=excluded)


def _covering_start_spec(draw: st.DrawFn, req_start: date) -> tuple[StartSpec, date]:
    margin = draw(st.integers(0, 15))
    start_date = req_start - timedelta(days=margin)
    if draw(st.booleans()):
        return StartSpec(kind="fixed", on_date=start_date), start_date
    anchor: Anchor = draw(st.sampled_from(("signature", "delivery", "first_publication")))
    return StartSpec(kind="anchor", anchor=anchor, months=0, days=0), start_date


def _covering_end_spec(draw: st.DrawFn, req_end: date) -> EndSpec:
    kind = draw(st.sampled_from(("fixed", "fixed", "perpetual")))
    if kind == "perpetual":
        return EndSpec(kind="perpetual")
    margin = draw(st.integers(0, 20))
    return EndSpec(kind="fixed", on_date=req_end + timedelta(days=margin))


def _non_matching_usage_term(
    draw: st.DrawFn,
    req: UsageRequest,
    *,
    effect: str,
) -> UsageTerm:
    """Build a usage term guaranteed to return cannot_match against ``req``."""
    assert isinstance(req.territories, tuple)
    mismatch_choices = ["usage", "channel", "dates"]
    other_territories = [t for t in _TERRITORIES if t not in req.territories]
    if other_territories:
        mismatch_choices.append("territory")
    mismatch = draw(st.sampled_from(mismatch_choices))

    # Non-mismatching dimensions may safely carry unstated/unclear uncertainty.
    ut_dim = (
        UsageTypes(
            state="stated",
            values=(draw(st.sampled_from([u for u in _USAGE_TYPES if u != req.usage_type])),),
        )
        if mismatch == "usage"
        else draw(_usage_types_dim_st())
    )
    ch_dim = (
        Channels(
            state="stated",
            values=(draw(st.sampled_from([c for c in _CHANNELS if c != req.channel])),),
        )
        if mismatch == "channel"
        else draw(_channels_dim_st())
    )
    terr_dim = (
        Territory(state="stated", mode="include", codes=(draw(st.sampled_from(other_territories)),))
        if mismatch == "territory"
        else draw(_territory_dim_st())
    )
    if mismatch == "dates":
        gap = draw(st.integers(1, 15))
        if draw(st.booleans()):
            s_spec = StartSpec(kind="fixed", on_date=req.start - timedelta(days=gap + 10))
            e_spec = EndSpec(kind="fixed", on_date=req.start - timedelta(days=gap))
        else:
            s_spec = StartSpec(kind="fixed", on_date=req.end + timedelta(days=gap))
            e_spec = EndSpec(kind="fixed", on_date=req.end + timedelta(days=gap + 10))
    else:
        s_spec = draw(_start_spec_st())
        e_spec = draw(_end_spec_st())

    return UsageTerm(
        category="usage",
        effect=effect,  # type: ignore[arg-type]
        scope=Scope(usage_types=ut_dim, channels=ch_dim),
        territory=terr_dim,
        start=s_spec,
        end=e_spec,
    )


@st.composite
def _permitted_case_st(
    draw: st.DrawFn,
    *,
    max_territories: int = 4,
) -> tuple[UsageRequest, EvaluationContext]:
    """Generate a valid (UsageRequest, EvaluationContext) guaranteed to be PERMITTED."""
    req = draw(_request_st(max_territories=max_territories))
    assert isinstance(req.territories, tuple)

    ag_id = "ag-0"
    rv_id = "rv-0"
    terms: list[TermRecord] = []
    relations: list[RelationRecord] = []
    approvals: list[ApprovalRecord] = []

    sig_date = req.start - timedelta(days=draw(st.integers(0, 15)))
    del_date = req.start - timedelta(days=draw(st.integers(0, 15)))
    pub_date = req.start - timedelta(days=draw(st.integers(0, 15)))
    camp_end_date = req.end + timedelta(days=draw(st.integers(0, 15)))

    # Decide covering usage grant shape: single grant, date-split grants, or territory-split grants.
    can_date_split = req.start < req.end
    can_terr_split = len(req.territories) >= 2
    split_options = ["single"]
    if can_date_split:
        split_options.append("date_split")
    if can_terr_split:
        split_options.append("territory_split")
    split_mode = draw(st.sampled_from(split_options))

    def _scope_covering_req() -> Scope:
        extra_u = [u for u in _USAGE_TYPES if u != req.usage_type]
        u_vals = (req.usage_type,) + tuple(
            draw(st.lists(st.sampled_from(extra_u), min_size=0, max_size=2, unique=True))
        )
        if draw(st.integers(1, 4)) == 1:
            ch_vals: tuple[ChannelValue, ...] = ("all",)
        else:
            extra_c = [c for c in _CHANNELS if c != req.channel]
            ch_vals = (req.channel,) + tuple(
                draw(st.lists(st.sampled_from(extra_c), min_size=0, max_size=2, unique=True))
            )
        return Scope(
            usage_types=UsageTypes(state="stated", values=u_vals),
            channels=Channels(state="stated", values=ch_vals),
        )

    def _make_covering_grant(
        tid: str,
        s_spec: StartSpec,
        e_spec: EndSpec,
        terr: Territory,
    ) -> TermRecord:
        has_pre = draw(st.integers(1, 3)) == 1
        preconditions = (
            (Precondition(kind="payment", description="Invoice paid"),) if has_pre else ()
        )
        rec = TermRecord(
            term_id=tid,
            term_key=f"k-{tid}",
            agreement_id=ag_id,
            rights_version_id=rv_id,
            payload_hash=f"h-{tid}",
            term=UsageTerm(
                category="usage",
                effect="grant",
                scope=_scope_covering_req(),
                territory=terr,
                start=s_spec,
                end=e_spec,
                preconditions=preconditions,
            ),
            evidence_refs=(f"ev-{tid}",),
        )
        if has_pre:
            approvals.append(
                ApprovalRecord(
                    approval_id=f"ap-{tid}",
                    term_key=rec.term_key,
                    payload_hash=rec.payload_hash,
                    status="met",
                    valid_from=req.start - timedelta(days=draw(st.integers(0, 5))),
                    valid_to=req.end + timedelta(days=draw(st.integers(0, 5))),
                )
            )
        return rec

    primary_grant: TermRecord
    if split_mode == "date_split":
        mid_ord = draw(st.integers(req.start.toordinal(), req.end.toordinal() - 1))
        mid = date.fromordinal(mid_ord)
        s1, a1 = _covering_start_spec(draw, req.start)
        sig_date = min(sig_date, a1)
        del_date = min(del_date, a1)
        pub_date = min(pub_date, a1)
        g1 = _make_covering_grant(
            "g-0-a",
            s1,
            EndSpec(kind="fixed", on_date=mid),
            _covering_territory_dim(draw, req.territories),
        )
        g2 = _make_covering_grant(
            "g-0-b",
            StartSpec(kind="fixed", on_date=mid + timedelta(days=1)),
            _covering_end_spec(draw, req.end),
            _covering_territory_dim(draw, req.territories),
        )
        terms.extend((g1, g2))
        primary_grant = g1
    elif split_mode == "territory_split":
        cut = draw(st.integers(1, len(req.territories) - 1))
        t_left = req.territories[:cut]
        t_right = req.territories[cut:]
        s1, a1 = _covering_start_spec(draw, req.start)
        sig_date = min(sig_date, a1)
        del_date = min(del_date, a1)
        pub_date = min(pub_date, a1)
        g1 = _make_covering_grant(
            "g-0-left",
            s1,
            _covering_end_spec(draw, req.end),
            _covering_territory_dim(draw, t_left),
        )
        g2 = _make_covering_grant(
            "g-0-right",
            StartSpec(kind="fixed", on_date=req.start),
            _covering_end_spec(draw, req.end),
            _covering_territory_dim(draw, t_right),
        )
        terms.extend((g1, g2))
        primary_grant = g1
    else:
        s1, a1 = _covering_start_spec(draw, req.start)
        sig_date = min(sig_date, a1)
        del_date = min(del_date, a1)
        pub_date = min(pub_date, a1)
        primary_grant = _make_covering_grant(
            "g-0-full",
            s1,
            _covering_end_spec(draw, req.end),
            _covering_territory_dim(draw, req.territories),
        )
        terms.append(primary_grant)

    # Safe relation variation: in-brand prohibition suppressed by exception_to from primary grant.
    if split_mode == "single" and draw(st.integers(1, 3)) == 1:
        p_sup = TermRecord(
            term_id="p-0-suppressed",
            term_key="k-p-0-suppressed",
            agreement_id=ag_id,
            rights_version_id=rv_id,
            payload_hash="h-p-0-suppressed",
            term=UsageTerm(
                category="usage",
                effect="prohibition",
                scope=_scope_covering_req(),
                territory=_covering_territory_dim(draw, req.territories),
                start=StartSpec(kind="fixed", on_date=req.start),
                end=_covering_end_spec(draw, req.end),
            ),
            evidence_refs=("ev-p-0-suppressed",),
        )
        terms.append(p_sup)
        relations.append(
            RelationRecord(
                relation_id="rel-0-exc",
                agreement_id=ag_id,
                rights_version_id=rv_id,
                relation="exception_to",
                from_term_id=primary_grant.term_id,
                to_term_id=p_sup.term_id,
            )
        )

    # Optional clearly non-matching restriction/uncertainty term (cannot_match).
    if draw(st.booleans()):
        eff_nm = draw(st.sampled_from(("grant", "prohibition")))
        terms.append(
            TermRecord(
                term_id="u-0-nonmatch",
                term_key="k-u-0-nonmatch",
                agreement_id=ag_id,
                rights_version_id=rv_id,
                payload_hash="h-u-0-nonmatch",
                term=_non_matching_usage_term(draw, req, effect=eff_nm),
                evidence_refs=("ev-u-0-nonmatch",),
            )
        )

    # Optional benign OwnershipTerm (creator_retains never forces review).
    if draw(st.integers(1, 4)) == 1:
        terms.append(
            TermRecord(
                term_id="o-0-retains",
                term_key="k-o-0-retains",
                agreement_id=ag_id,
                rights_version_id=rv_id,
                payload_hash="h-o-0-retains",
                term=OwnershipTerm(
                    category="ownership",
                    kind="creator_retains",
                    details=Text(state="stated", value="Creator retains ownership"),
                ),
                evidence_refs=("ev-o-0-retains",),
            )
        )

    # Ensure requested edits are clearly allowed.
    if req.edits:
        extra_edits = [e for e in _EDITS if e not in req.edits]
        e_vals = req.edits + tuple(
            draw(st.lists(st.sampled_from(extra_edits), min_size=0, max_size=1, unique=True))
            if extra_edits
            else ()
        )
        terms.append(
            TermRecord(
                term_id="e-0-allow",
                term_key="k-e-0-allow",
                agreement_id=ag_id,
                rights_version_id=rv_id,
                payload_hash="h-e-0-allow",
                term=EditingTerm(
                    category="editing",
                    effect="allow",
                    edits=EditTypes(state="stated", values=e_vals),
                    scope=_scope_covering_req(),
                ),
                evidence_refs=("ev-e-0-allow",),
            )
        )

    # Optional confirmed termination strictly after req.end.
    termination = (
        TerminationSpec(
            state="confirmed",
            effective_on=req.end + timedelta(days=draw(st.integers(1, 30))),
        )
        if draw(st.integers(1, 4)) == 1
        else TerminationSpec(state="not_terminated")
    )

    # Optional confirmed category_states.
    cat_states: tuple[tuple[str, str], ...] = (
        (("usage", "present"), ("editing", "present")) if draw(st.booleans()) else ()
    )

    ag0 = AgreementInput(
        agreement_id=ag_id,
        brand_id=req.brand_id,
        rights_version_id=rv_id,
        has_unreviewed_document=False,
        anchors=AnchorDates(
            signature=sig_date,
            delivery=del_date,
            first_publication=pub_date,
            campaign_end=camp_end_date,
        ),
        termination=termination,
        category_states=cat_states,  # type: ignore[arg-type]
        terms=tuple(terms),
        relations=tuple(relations),
    )

    agreements: list[AgreementInput] = [ag0]
    if draw(st.integers(1, 3)) == 1:
        other_brand = "brand-b" if req.brand_id == "brand-a" else "brand-a"
        ag1_brand = draw(st.sampled_from((req.brand_id, other_brand)))
        ag1_terms: list[TermRecord] = []
        if draw(st.booleans()):
            ag1_terms.append(
                TermRecord(
                    term_id="u-1-nonmatch",
                    term_key="k-u-1-nonmatch",
                    agreement_id="ag-1",
                    rights_version_id="rv-1",
                    payload_hash="h-u-1-nonmatch",
                    term=_non_matching_usage_term(
                        draw, req, effect=draw(st.sampled_from(("grant", "prohibition")))
                    ),
                    evidence_refs=("ev-u-1-nonmatch",),
                )
            )
        if ag1_brand != req.brand_id and draw(st.booleans()):
            ag1_terms.append(
                TermRecord(
                    term_id="e-1-otherbrand",
                    term_key="k-e-1-otherbrand",
                    agreement_id="ag-1",
                    rights_version_id="rv-1",
                    payload_hash="h-e-1-otherbrand",
                    term=EditingTerm(
                        category="editing",
                        effect="allow",
                        edits=EditTypes(state="stated", values=_EDITS[:2]),
                        scope=_scope_covering_req(),
                    ),
                    evidence_refs=("ev-e-1-otherbrand",),
                )
            )
        agreements.append(
            AgreementInput(
                agreement_id="ag-1",
                brand_id=ag1_brand,
                rights_version_id="rv-1",
                has_unreviewed_document=False,
                anchors=AnchorDates(signature=sig_date),
                termination=TerminationSpec(state="not_terminated"),
                terms=tuple(ag1_terms),
            )
        )

    return req, EvaluationContext(agreements=tuple(agreements), approvals=tuple(approvals))


@st.composite
def _partial_or_expired_case_st(
    draw: st.DrawFn,
    *,
    max_territories: int = 3,
) -> tuple[UsageRequest, EvaluationContext]:
    """Generate partial-coverage, expired, or terminated cases for Property 6."""
    req = draw(_request_st(max_territories=max_territories))
    assert isinstance(req.territories, tuple)
    mode = draw(
        st.sampled_from(
            ("early_end", "late_start", "mid_gap", "partial_territory", "terminated_mid")
        )
    )
    scope = Scope(
        usage_types=UsageTypes(state="stated", values=(req.usage_type,)),
        channels=Channels(state="stated", values=(req.channel,)),
    )
    terms: list[TermRecord] = []
    termination = TerminationSpec(state="not_terminated")

    if mode == "early_end":
        end_d = req.end - timedelta(days=draw(st.integers(1, 10)))
        terms.append(
            TermRecord(
                "g-exp",
                "k-g-exp",
                "ag-0",
                "rv-0",
                "h-g-exp",
                UsageTerm(
                    category="usage",
                    effect="grant",
                    scope=scope,
                    territory=Territory(state="stated", mode="include", codes=req.territories),
                    start=StartSpec(kind="fixed", on_date=req.start - timedelta(days=5)),
                    end=EndSpec(kind="fixed", on_date=end_d),
                ),
                ("ev-exp",),
            )
        )
    elif mode == "late_start":
        start_d = req.start + timedelta(days=draw(st.integers(1, 10)))
        terms.append(
            TermRecord(
                "g-late",
                "k-g-late",
                "ag-0",
                "rv-0",
                "h-g-late",
                UsageTerm(
                    category="usage",
                    effect="grant",
                    scope=scope,
                    territory=Territory(state="stated", mode="include", codes=req.territories),
                    start=StartSpec(kind="fixed", on_date=start_d),
                    end=EndSpec(kind="fixed", on_date=req.end + timedelta(days=5)),
                ),
                ("ev-late",),
            )
        )
    elif mode == "mid_gap" and (req.end - req.start).days >= 2:
        gap_day = req.start + timedelta(days=draw(st.integers(1, (req.end - req.start).days - 1)))
        terms.append(
            TermRecord(
                "g-pre",
                "k-g-pre",
                "ag-0",
                "rv-0",
                "h-g-pre",
                UsageTerm(
                    category="usage",
                    effect="grant",
                    scope=scope,
                    territory=Territory(state="stated", mode="include", codes=req.territories),
                    start=StartSpec(kind="fixed", on_date=req.start),
                    end=EndSpec(kind="fixed", on_date=gap_day - timedelta(days=1)),
                ),
                ("ev-pre",),
            )
        )
        terms.append(
            TermRecord(
                "g-post",
                "k-g-post",
                "ag-0",
                "rv-0",
                "h-g-post",
                UsageTerm(
                    category="usage",
                    effect="grant",
                    scope=scope,
                    territory=Territory(state="stated", mode="include", codes=req.territories),
                    start=StartSpec(kind="fixed", on_date=gap_day + timedelta(days=1)),
                    end=EndSpec(kind="fixed", on_date=req.end),
                ),
                ("ev-post",),
            )
        )
    elif mode == "partial_territory" and len(req.territories) >= 2:
        keep = draw(st.integers(1, len(req.territories) - 1))
        terms.append(
            TermRecord(
                "g-pt",
                "k-g-pt",
                "ag-0",
                "rv-0",
                "h-g-pt",
                UsageTerm(
                    category="usage",
                    effect="grant",
                    scope=scope,
                    territory=Territory(
                        state="stated", mode="include", codes=req.territories[:keep]
                    ),
                    start=StartSpec(kind="fixed", on_date=req.start),
                    end=EndSpec(kind="fixed", on_date=req.end),
                ),
                ("ev-pt",),
            )
        )
    else:
        term_day = req.start + timedelta(days=draw(st.integers(0, (req.end - req.start).days)))
        termination = TerminationSpec(state="confirmed", effective_on=term_day)
        terms.append(
            TermRecord(
                "g-tm",
                "k-g-tm",
                "ag-0",
                "rv-0",
                "h-g-tm",
                UsageTerm(
                    category="usage",
                    effect="grant",
                    scope=scope,
                    territory=Territory(state="stated", mode="include", codes=req.territories),
                    start=StartSpec(kind="fixed", on_date=req.start),
                    end=EndSpec(kind="fixed", on_date=req.end + timedelta(days=5)),
                ),
                ("ev-tm",),
            )
        )

    if req.edits:
        terms.append(
            TermRecord(
                "e-p",
                "k-e-p",
                "ag-0",
                "rv-0",
                "h-e-p",
                EditingTerm(
                    category="editing",
                    effect="allow",
                    edits=EditTypes(state="stated", values=req.edits),
                    scope=scope,
                ),
                ("ev-ep",),
            )
        )

    ag = AgreementInput(
        agreement_id="ag-0",
        brand_id=req.brand_id,
        rights_version_id="rv-0",
        has_unreviewed_document=False,
        termination=termination,
        terms=tuple(terms),
    )
    return req, EvaluationContext(agreements=(ag,))


@st.composite
def _p6_case_st(draw: st.DrawFn) -> tuple[UsageRequest, EvaluationContext]:
    """Mix permitted, partial/expired, and arbitrary uncertain/conflicting cases."""
    bucket = draw(
        st.sampled_from(("permitted", "permitted", "partial_expired", "partial_expired", "general"))
    )
    if bucket == "permitted":
        return draw(_permitted_case_st(max_territories=3))
    if bucket == "partial_expired":
        return draw(_partial_or_expired_case_st(max_territories=3))
    return (
        draw(_request_st(max_territories=3)),
        draw(_context_st(allow_relations=True)),
    )


def _serialize_json(obj: Any) -> str:
    return json.dumps(asdict(obj), sort_keys=True, default=lambda v: v.isoformat())


# Property 1: Reordering agreements, terms, relations, approvals, territories, edits.
@given(
    req=_request_st(),
    ctx=_context_st(allow_relations=True),
    data=st.data(),
)
def test_property_1_reordering_invariance(
    req: UsageRequest,
    ctx: EvaluationContext,
    data: st.DataObject,
) -> None:
    d_orig = evaluate(req, ctx)
    e_orig = explain(d_orig, req)

    perm_agreements = []
    for ag in data.draw(st.permutations(list(ctx.agreements))):
        perm_agreements.append(
            AgreementInput(
                agreement_id=ag.agreement_id,
                brand_id=ag.brand_id,
                rights_version_id=ag.rights_version_id,
                has_unreviewed_document=ag.has_unreviewed_document,
                anchors=ag.anchors,
                termination=ag.termination,
                category_states=tuple(data.draw(st.permutations(list(ag.category_states)))),
                terms=tuple(data.draw(st.permutations(list(ag.terms)))),
                relations=tuple(data.draw(st.permutations(list(ag.relations)))),
            )
        )
    req_perm = UsageRequest(
        brand_id=req.brand_id,
        usage_type=req.usage_type,
        channel=req.channel,
        territories=tuple(data.draw(st.permutations(list(req.territories)))),
        start=req.start,
        end=req.end,
        edits=tuple(data.draw(st.permutations(list(req.edits)))),
    )
    ctx_perm = EvaluationContext(
        agreements=tuple(perm_agreements),
        approvals=tuple(data.draw(st.permutations(list(ctx.approvals)))),
    )

    d_perm = evaluate(req_perm, ctx_perm)
    e_perm = explain(d_perm, req_perm)
    assert d_perm == d_orig
    assert e_perm == e_orig


# Property 2: Equal inputs yield equal serialized decisions, explanations, and inputs_hash.
@given(req=_request_st(), ctx=_context_st(allow_relations=True))
def test_property_2_equal_input_determinism(req: UsageRequest, ctx: EvaluationContext) -> None:
    d1 = evaluate(req, ctx)
    d2 = evaluate(req, ctx)
    assert d1.inputs_hash == d2.inputs_hash
    assert _serialize_json(d1) == _serialize_json(d2)
    assert _serialize_json(explain(d1, req)) == _serialize_json(explain(d2, req))


# Property 3: Without relations, adding a prohibition or uncertain term never creates permission.
@given(
    req=_request_st(),
    ctx=_context_st(allow_relations=False, force_published=True),
    extra_term=st.one_of(_usage_term_st(effect="prohibition"), _uncertain_usage_term_st()),
)
def test_property_3_adding_restriction_or_uncertainty_never_creates_permission(
    req: UsageRequest,
    ctx: EvaluationContext,
    extra_term: UsageTerm,
) -> None:
    base_dec = evaluate(req, ctx)
    if base_dec.outcome == "PERMITTED_UNDER_RECORDED_TERMS":
        return

    ag0 = ctx.agreements[0]
    assert ag0.rights_version_id is not None
    extra_rec = TermRecord(
        term_id="extra-restrict",
        term_key="k-extra-restrict",
        agreement_id=ag0.agreement_id,
        rights_version_id=ag0.rights_version_id,
        payload_hash="h-extra-restrict",
        term=extra_term,
        evidence_refs=("ev-extra",),
    )
    ag0_mod = AgreementInput(
        agreement_id=ag0.agreement_id,
        brand_id=ag0.brand_id,
        rights_version_id=ag0.rights_version_id,
        has_unreviewed_document=ag0.has_unreviewed_document,
        anchors=ag0.anchors,
        termination=ag0.termination,
        category_states=ag0.category_states,
        terms=(*ag0.terms, extra_rec),
        relations=(),
    )
    mod_ctx = EvaluationContext(
        agreements=(ag0_mod, *ctx.agreements[1:]),
        approvals=ctx.approvals,
    )
    assert evaluate(req, mod_ctx).outcome != "PERMITTED_UNDER_RECORDED_TERMS"


# Property 4: Without relations, removing a grant never creates a permission.
@given(
    req=_request_st(),
    ctx=_context_st(allow_relations=False, force_published=True, require_grant=True),
)
def test_property_4_removing_grant_never_creates_permission(
    req: UsageRequest,
    ctx: EvaluationContext,
) -> None:
    base_dec = evaluate(req, ctx)
    dropped = False
    for ag_idx, ag in enumerate(ctx.agreements):
        grant_indices = [
            i
            for i, t in enumerate(ag.terms)
            if isinstance(t.term, UsageTerm) and t.term.effect == "grant"
        ]
        if not grant_indices:
            continue
        dropped = True
        drop_idx = grant_indices[0]
        new_terms = ag.terms[:drop_idx] + ag.terms[drop_idx + 1 :]
        ag_mod = AgreementInput(
            agreement_id=ag.agreement_id,
            brand_id=ag.brand_id,
            rights_version_id=ag.rights_version_id,
            has_unreviewed_document=ag.has_unreviewed_document,
            anchors=ag.anchors,
            termination=ag.termination,
            category_states=ag.category_states,
            terms=new_terms,
            relations=(),
        )
        new_agreements = ctx.agreements[:ag_idx] + (ag_mod,) + ctx.agreements[ag_idx + 1 :]
        mod_ctx = EvaluationContext(agreements=new_agreements, approvals=ctx.approvals)
        if base_dec.outcome != "PERMITTED_UNDER_RECORDED_TERMS":
            assert evaluate(req, mod_ctx).outcome != "PERMITTED_UNDER_RECORDED_TERMS"
        break
    assert dropped


# Property 5: With relations, a permitted result has clear-grant provenance on every atom.
@given(case=_permitted_case_st())
def test_property_5_permitted_result_has_clear_grant_for_every_atom(
    case: tuple[UsageRequest, EvaluationContext],
) -> None:
    req, ctx = case
    dec = evaluate(req, ctx)
    assert dec.outcome == "PERMITTED_UNDER_RECORDED_TERMS"
    assert dec.atoms
    for atom_trace in dec.atoms:
        assert atom_trace.state == "ALLOW"
        assert atom_trace.reason_codes == ()
        atom = UsageAtom(
            territory=atom_trace.territory,
            start=atom_trace.start,
            end=atom_trace.end,
            usage_type=req.usage_type,
            channel=req.channel,
        )
        matched = match_atom(atom, ctx, advertiser_brand_id=req.brand_id)
        clear_grants = [
            m
            for m in matched.usage_matches
            if m.effect == "grant"
            and m.brand_in_scope
            and not m.suppressed_by_exception_ids
            and m.match == "clear_match"
        ]
        assert clear_grants
        prov_ids = {p.term_id for p in atom_trace.provenance}
        assert any(g.term_id in prov_ids for g in clear_grants)


# Property 6: Complete territory/date partition equivalence.
@given(case=_p6_case_st(), data=st.data())
def test_property_6_complete_partition_equivalence(
    case: tuple[UsageRequest, EvaluationContext],
    data: st.DataObject,
) -> None:
    req, ctx = case
    assert req.territories != "WORLDWIDE"
    start_ord = req.start.toordinal()
    end_ord = req.end.toordinal()
    if start_ord < end_ord:
        interior = data.draw(
            st.lists(
                st.integers(min_value=start_ord + 1, max_value=end_ord),
                min_size=0,
                max_size=3,
                unique=True,
            )
        )
    else:
        interior = []

    cuts = sorted({start_ord, *interior, end_ord + 1})
    subranges = [
        (date.fromordinal(cuts[i]), date.fromordinal(cuts[i + 1] - 1)) for i in range(len(cuts) - 1)
    ]
    assert subranges[0][0] == req.start
    assert subranges[-1][1] == req.end

    original_permitted = evaluate(req, ctx).outcome == "PERMITTED_UNDER_RECORDED_TERMS"

    sub_permitted: list[bool] = []
    for territory in req.territories:
        covered_days: list[int] = []
        for s_date, e_date in subranges:
            covered_days.extend(range(s_date.toordinal(), e_date.toordinal() + 1))
            sub_req = UsageRequest(
                brand_id=req.brand_id,
                usage_type=req.usage_type,
                channel=req.channel,
                territories=(territory,),
                start=s_date,
                end=e_date,
                edits=req.edits,
            )
            sub_permitted.append(evaluate(sub_req, ctx).outcome == "PERMITTED_UNDER_RECORDED_TERMS")
        assert covered_days == list(range(start_ord, end_ord + 1))

    assert original_permitted == all(sub_permitted)


# Property 7: Atoms partition the request with no gap, no overlap, and unique keys.
@given(
    req=_request_st(max_territories=4),
    ctx=_context_st(allow_relations=True, force_published=True, allow_unreviewed=False),
)
def test_property_7_atom_partition_correctness(req: UsageRequest, ctx: EvaluationContext) -> None:
    assert not any(ag.has_unreviewed_document for ag in ctx.agreements)
    dec = evaluate(req, ctx)
    assert req.territories != "WORLDWIDE"
    expected_territories = set(req.expanded_territories())
    expected_days = list(range(req.start.toordinal(), req.end.toordinal() + 1))

    seen_keys: set[tuple[str, date, date]] = set()
    days_by_territory: dict[str, list[int]] = {t: [] for t in expected_territories}
    for atom in dec.atoms:
        key = (atom.territory, atom.start, atom.end)
        assert key not in seen_keys
        seen_keys.add(key)
        assert atom.territory in expected_territories
        days_by_territory[atom.territory].extend(
            range(atom.start.toordinal(), atom.end.toordinal() + 1)
        )

    assert set(days_by_territory) == expected_territories
    for terr in expected_territories:
        assert days_by_territory[terr] == expected_days
