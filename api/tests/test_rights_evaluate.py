from datetime import date

from app.rights_engine.dates import AnchorDates, ResolvedDate, TerminationSpec
from app.rights_engine.evaluate import (
    ENGINE_VERSION,
    atomise_request,
    atomise_segments,
    evaluate,
    evaluate_approvals_on_segment,
)
from app.rights_engine.matching import (
    AgreementInput,
    ApprovalRecord,
    EvaluationContext,
    RelationRecord,
    TermRecord,
    UsageRequest,
)
from app.rights_engine.territories import ISO_3166_1_ALPHA_2_CODES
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
    usage_values: tuple[str, ...] = ("paid",),
    usage_state: str = "stated",
    channel_values: tuple[str, ...] = ("instagram",),
    channel_state: str = "stated",
    territory_mode: str | None = "include",
    territory_codes: tuple[str, ...] = ("IN",),
    territory_state: str = "stated",
    start: StartSpec | None = None,
    end: EndSpec | None = None,
    preconditions: tuple[Precondition, ...] = (),
) -> UsageTerm:
    return UsageTerm(
        category="usage",
        effect=effect,  # type: ignore[arg-type]
        scope=Scope(
            usage_types=UsageTypes(
                state=usage_state,  # type: ignore[arg-type]
                values=() if usage_state != "stated" else usage_values,  # type: ignore[arg-type]
            ),
            channels=Channels(
                state=channel_state,  # type: ignore[arg-type]
                values=() if channel_state != "stated" else channel_values,  # type: ignore[arg-type]
            ),
        ),
        territory=Territory(
            state=territory_state,  # type: ignore[arg-type]
            mode=None if territory_state != "stated" else territory_mode,  # type: ignore[arg-type]
            codes=() if territory_state != "stated" else territory_codes,
        ),
        start=start or StartSpec(kind="fixed", on_date=date(2027, 1, 1)),
        end=end or EndSpec(kind="fixed", on_date=date(2027, 12, 31)),
        preconditions=preconditions,
    )


def _edit(
    *,
    effect: str = "allow",
    edits: tuple[str, ...] = ("crop",),
    edit_state: str = "stated",
    usage_values: tuple[str, ...] = ("paid",),
    channel_values: tuple[str, ...] = ("instagram",),
) -> EditingTerm:
    return EditingTerm(
        category="editing",
        effect=effect,  # type: ignore[arg-type]
        edits=EditTypes(
            state=edit_state,  # type: ignore[arg-type]
            values=() if edit_state != "stated" else edits,  # type: ignore[arg-type]
        ),
        scope=Scope(
            usage_types=UsageTypes(state="stated", values=usage_values),  # type: ignore[arg-type]
            channels=Channels(state="stated", values=channel_values),  # type: ignore[arg-type]
        ),
    )


def _rec(
    term_id: str,
    term: UsageTerm | EditingTerm | ApprovalTerm | OwnershipTerm,
    *,
    ag: str = "ag-1",
    rv: str = "rv-1",
    ev: tuple[str, ...] = ("ev-1",),
    payload_hash: str | None = None,
) -> TermRecord:
    return TermRecord(
        term_id=term_id,
        term_key=f"key-{term_id}",
        agreement_id=ag,
        rights_version_id=rv,
        payload_hash=payload_hash or f"hash-{term_id}",
        term=term,
        evidence_refs=ev,
    )


def _ag(
    terms: tuple[TermRecord, ...] = (),
    *,
    ag_id: str = "ag-1",
    brand_id: str = "brand-a",
    rv_id: str | None = "rv-1",
    unreviewed: bool = False,
    anchors: AnchorDates | None = None,
    termination: TerminationSpec | None = None,
    category_states: tuple[tuple[str, str], ...] = (),
    relations: tuple[RelationRecord, ...] = (),
) -> AgreementInput:
    return AgreementInput(
        agreement_id=ag_id,
        brand_id=brand_id,
        rights_version_id=rv_id,
        has_unreviewed_document=unreviewed,
        anchors=anchors if anchors is not None else AnchorDates(),
        termination=termination
        if termination is not None
        else TerminationSpec(state="not_terminated"),
        category_states=category_states,  # type: ignore[arg-type]
        terms=terms,
        relations=relations,
    )


def test_step1_safety_gates() -> None:
    req = _req()

    d_none = evaluate(req, EvaluationContext())
    assert d_none.outcome == "REQUIRES_REVIEW"
    assert d_none.reason_codes == ("NO_LINKED_AGREEMENT",)
    assert d_none.engine_version == ENGINE_VERSION == "2.0.0"

    d_no_rv = evaluate(req, EvaluationContext(agreements=(_ag(rv_id=None),)))
    assert d_no_rv.outcome == "REQUIRES_REVIEW"
    assert d_no_rv.reason_codes == ("NO_PUBLISHED_RIGHTS",)

    d_unrev = evaluate(req, EvaluationContext(agreements=(_ag(unreviewed=True),)))
    assert d_unrev.outcome == "REQUIRES_REVIEW"
    assert d_unrev.reason_codes == ("UNREVIEWED_DOCUMENT",)

    for cat in ("usage", "approval", "termination"):
        d_cat = evaluate(
            req,
            EvaluationContext(agreements=(_ag(category_states=((cat, "unclear"),)),)),
        )
        assert d_cat.outcome == "REQUIRES_REVIEW"
        assert d_cat.reason_codes == ("CATEGORY_UNCLEAR",)

    # Unclear editing gates ONLY when edits are requested.
    grant = _rec("g1", _usage())
    d_edit_no_req = evaluate(
        _req(edits=()),
        EvaluationContext(agreements=(_ag((grant,), category_states=(("editing", "unclear"),)),)),
    )
    assert d_edit_no_req.outcome == "PERMITTED_UNDER_RECORDED_TERMS"

    d_edit_req = evaluate(
        _req(edits=("crop",)),
        EvaluationContext(agreements=(_ag((grant,), category_states=(("editing", "unclear"),)),)),
    )
    assert d_edit_req.outcome == "REQUIRES_REVIEW"
    assert d_edit_req.reason_codes == ("CATEGORY_UNCLEAR",)

    # Unclear exclusivity / extension_option do NOT gate independently.
    d_non_gate = evaluate(
        req,
        EvaluationContext(
            agreements=(
                _ag(
                    (grant,),
                    category_states=(("exclusivity", "unclear"), ("extension_option", "unclear")),
                ),
            )
        ),
    )
    assert d_non_gate.outcome == "PERMITTED_UNDER_RECORDED_TERMS"


def test_atomisation_partition_worldwide_and_date_max_safety() -> None:
    # Single-day request.
    segs, atoms = atomise_request(
        _req(territories=("IN", "AE"), start=date(2027, 3, 1), end=date(2027, 3, 1)),
        EvaluationContext(agreements=(_ag((_rec("g1", _usage()),)),)),
    )
    assert len(segs) == 1
    assert [(a.territory, a.start, a.end) for a in atoms] == [
        ("AE", date(2027, 3, 1), date(2027, 3, 1)),
        ("IN", date(2027, 3, 1), date(2027, 3, 1)),
    ]

    # One-day gap creates 3 disjoint contiguous segments with zero overlap.
    g1 = _rec(
        "g1",
        _usage(
            start=StartSpec(kind="fixed", on_date=date(2027, 3, 1)),
            end=EndSpec(kind="fixed", on_date=date(2027, 3, 10)),
        ),
    )
    g2 = _rec(
        "g2",
        _usage(
            start=StartSpec(kind="fixed", on_date=date(2027, 3, 12)),
            end=EndSpec(kind="fixed", on_date=date(2027, 3, 31)),
        ),
    )
    segs_gap = atomise_segments(_req(), EvaluationContext(agreements=(_ag((g1, g2)),)))
    assert [(s.start, s.end) for s in segs_gap] == [
        (date(2027, 3, 1), date(2027, 3, 10)),
        (date(2027, 3, 11), date(2027, 3, 11)),
        (date(2027, 3, 12), date(2027, 3, 31)),
    ]

    # WORLDWIDE expansion uses pinned 249 ISO alpha-2 codes.
    ww_req = _req(territories="WORLDWIDE", start=date(2027, 3, 1), end=date(2027, 3, 1))
    _, ww_atoms = atomise_request(ww_req, EvaluationContext(agreements=(_ag((g1,)),)))
    assert len(ww_atoms) == len(ISO_3166_1_ALPHA_2_CODES)

    # date.max does NOT raise OverflowError when collecting exclusive end + 1 cut point.
    max_req = _req(start=date(9999, 12, 30), end=date(9999, 12, 31))
    max_grant = _rec(
        "gmax",
        _usage(
            start=StartSpec(kind="fixed", on_date=date(9999, 12, 30)),
            end=EndSpec(kind="fixed", on_date=date(9999, 12, 31)),
        ),
    )
    max_ap = ApprovalRecord(
        "ap-max", "key-gmax", "hash-gmax", "met", date(9999, 12, 30), date(9999, 12, 31)
    )
    max_dec = evaluate(
        max_req, EvaluationContext(agreements=(_ag((max_grant,)),), approvals=(max_ap,))
    )
    assert max_dec.outcome == "PERMITTED_UNDER_RECORDED_TERMS"
    assert max_dec.covered_until == date(9999, 12, 31)


def test_approvals_preconditions_revocation_and_non_merging() -> None:
    # Combined met intervals + revocation overriding overlapping dates only.
    approvals = (
        ApprovalRecord("ap1", "k", "h1", "met", date(2027, 3, 1), date(2027, 3, 15)),
        ApprovalRecord("ap2", "k", "h1", "met", date(2027, 3, 16), date(2027, 3, 31)),
        ApprovalRecord("ap3", "k", "h1", "revoked", date(2027, 3, 10), date(2027, 3, 12)),
        ApprovalRecord("ap4", "k", "wrong-hash", "met", date(2027, 3, 10), date(2027, 3, 12)),
    )
    ok_full, _ = evaluate_approvals_on_segment(
        "k", "h1", date(2027, 3, 1), date(2027, 3, 9), approvals
    )
    assert ok_full is True
    ok_rev, _ = evaluate_approvals_on_segment(
        "k", "h1", date(2027, 3, 10), date(2027, 3, 12), approvals
    )
    assert ok_rev is False
    ok_after, _ = evaluate_approvals_on_segment(
        "k", "h1", date(2027, 3, 13), date(2027, 3, 31), approvals
    )
    assert ok_after is True

    # Two grants: G1 satisfied (multiple preconditions covered by ONE term-level met record),
    # G2 unsatisfied -> ALLOW (never need to merge).
    g1 = _rec(
        "g1",
        _usage(
            preconditions=(
                Precondition(kind="payment", description="Invoice paid"),
                Precondition(kind="delivery", description="Master delivered"),
            )
        ),
    )
    g2 = _rec(
        "g2",
        _usage(preconditions=(Precondition(kind="approval", description="Written sign-off"),)),
    )
    ap_g1 = ApprovalRecord(
        "ap-g1", g1.term_key, g1.payload_hash, "met", date(2027, 3, 1), date(2027, 3, 31)
    )
    d_ok = evaluate(_req(), EvaluationContext(agreements=(_ag((g1, g2)),), approvals=(ap_g1,)))
    assert d_ok.outcome == "PERMITTED_UNDER_RECORDED_TERMS"

    # Without ap_g1 -> CONDITIONAL / PRECONDITION_UNMET.
    d_cond = evaluate(_req(), EvaluationContext(agreements=(_ag((g1, g2)),)))
    assert d_cond.outcome == "REQUIRES_REVIEW"
    assert d_cond.reason_codes == ("PRECONDITION_UNMET",)

    # Matching clear ApprovalTerm without approval record blocks unconditional grant -> CONDITIONAL.
    g_plain = _rec("gp", _usage())
    ap_term = _rec(
        "ap-t",
        ApprovalTerm(
            category="approval",
            scope=Scope(
                usage_types=UsageTypes(state="stated", values=("paid",)),
                channels=Channels(state="stated", values=("instagram",)),
            ),
            approver=Text(state="stated", value="Creator"),
            method=Text(state="stated", value="Email"),
        ),
    )
    d_ap_missing = evaluate(_req(), EvaluationContext(agreements=(_ag((g_plain, ap_term)),)))
    assert d_ap_missing.outcome == "REQUIRES_REVIEW"
    assert d_ap_missing.reason_codes == ("PRECONDITION_UNMET",)

    # Decision #5: possible ApprovalTerm WITHOUT a clear grant must NOT trigger Rule 5.
    ap_unclear = _rec(
        "ap-u",
        ApprovalTerm(
            category="approval",
            scope=Scope(
                usage_types=UsageTypes(state="stated", values=("paid",)),
                channels=Channels(state="stated", values=("instagram",)),
            ),
            approver=Text(state="unclear"),
            method=Text(state="stated", value="Email"),
        ),
    )
    d_no_grant = evaluate(_req(), EvaluationContext(agreements=(_ag((ap_unclear,)),)))
    assert d_no_grant.outcome == "NOT_PERMITTED"
    assert d_no_grant.reason_codes == ("BRAND_NOT_LICENSED",)


def test_rules_1_to_11_precedence_and_decisions_3_4() -> None:
    req = _req()
    g = _rec("g1", _usage(effect="grant"))
    g_ae = _rec("g-ae", _usage(effect="grant", territory_codes=("AE",)))
    p = _rec("p1", _usage(effect="prohibition"))
    p_poss = _rec("p-poss", _usage(effect="prohibition", channel_state="unclear"))
    g_poss = _rec("g-poss", _usage(effect="grant", channel_state="unclear"))
    g_anchor = _rec(
        "g-anc",
        _usage(
            effect="grant",
            start=StartSpec(kind="anchor", anchor="first_publication"),
            end=EndSpec(kind="duration", anchor="licence_start", months=12),
        ),
    )

    # Rule 1: contradicts conflict.
    d1 = evaluate(
        req,
        EvaluationContext(
            agreements=(
                _ag(
                    (g, g_ae),
                    relations=(RelationRecord("r1", "ag-1", "rv-1", "contradicts", "g1", "g-ae"),),
                ),
            )
        ),
    )
    assert d1.atoms[0].state == "CONFLICT"
    assert d1.reason_codes == ("CONFLICTING_TERMS",)

    # Rule 2: cross-agreement clear grant + clear prohibition -> CONFLICT.
    d2 = evaluate(
        req,
        EvaluationContext(
            agreements=(
                _ag((g,), ag_id="ag-1", brand_id="brand-a", rv_id="rv-1"),
                _ag(
                    (_rec("p2", _usage(effect="prohibition"), ag="ag-2", rv="rv-2"),),
                    ag_id="ag-2",
                    brand_id="brand-b",
                    rv_id="rv-2",
                ),
            )
        ),
    )
    assert d2.atoms[0].state == "CONFLICT"
    assert d2.outcome == "REQUIRES_REVIEW"

    # Rule 3: clear prohibition + possible grant -> CONFLICT.
    d3 = evaluate(req, EvaluationContext(agreements=(_ag((p, g_poss)),)))
    assert d3.atoms[0].state == "CONFLICT"

    # Rule 4: clear prohibition -> DENY.
    d4 = evaluate(req, EvaluationContext(agreements=(_ag((p,)),)))
    assert d4.outcome == "NOT_PERMITTED"
    assert d4.atoms[0].state == "DENY"
    assert d4.reason_codes == ("EXPLICIT_PROHIBITION",)

    # Rule 5: clear grant + possible prohibition -> UNKNOWN / UNCLEAR_TERM.
    d5 = evaluate(req, EvaluationContext(agreements=(_ag((g, p_poss)),)))
    assert d5.atoms[0].state == "UNKNOWN"
    assert d5.reason_codes == ("UNCLEAR_TERM",)

    # Rule 8: missing anchor -> UNKNOWN / ANCHOR_DATE_MISSING.
    d8 = evaluate(req, EvaluationContext(agreements=(_ag((g_anchor,)),)))
    assert d8.atoms[0].state == "UNKNOWN"
    assert d8.reason_codes == ("ANCHOR_DATE_MISSING",)

    # Decision #4: Rule 9 OWNERSHIP_REVIEW precedes Rule 10 EXPIRED (and keeps expiry provenance).
    g_expired = _rec(
        "g-exp",
        _usage(
            start=StartSpec(kind="fixed", on_date=date(2027, 1, 1)),
            end=EndSpec(kind="fixed", on_date=date(2027, 2, 28)),
        ),
    )
    own_joint = _rec(
        "own-j",
        OwnershipTerm(
            category="ownership", kind="joint", details=Text(state="stated", value="Joint")
        ),
    )
    d9 = evaluate(req, EvaluationContext(agreements=(_ag((g_expired, own_joint)),)))
    assert d9.atoms[0].state == "UNKNOWN"
    assert d9.reason_codes == ("OWNERSHIP_REVIEW",)
    assert {p.term_id for p in d9.atoms[0].provenance} == {"g-exp", "own-j"}

    # Decision #3: terminated (ag-1) + naturally ended (ag-2) ->
    # AGREEMENT_TERMINATED primary, LICENCE_ENDED preserved.
    g_term = _rec("g-t", _usage())
    g_nat_end = _rec(
        "g-nat",
        _usage(
            start=StartSpec(kind="fixed", on_date=date(2027, 1, 1)),
            end=EndSpec(kind="fixed", on_date=date(2027, 2, 28)),
        ),
        ag="ag-2",
        rv="rv-2",
    )
    d_term = evaluate(
        req,
        EvaluationContext(
            agreements=(
                _ag(
                    (g_term,),
                    termination=TerminationSpec(state="confirmed", effective_on=date(2027, 2, 15)),
                ),
                _ag((g_nat_end,), ag_id="ag-2", rv_id="rv-2"),
            )
        ),
    )
    assert d_term.outcome == "EXPIRED"
    assert d_term.reason_codes[0] == "AGREEMENT_TERMINATED"
    assert "LICENCE_ENDED" in d_term.reason_codes

    # Decision #3: fully replaced grant -> NONE / NO_GRANT_FOR_DATES (not EXPIRED).
    g_old = _rec("g-old", _usage())
    g_new = _rec(
        "g-new",
        _usage(
            usage_values=("organic",),
            start=StartSpec(kind="fixed", on_date=date(2027, 1, 1)),
            end=EndSpec(kind="fixed", on_date=date(2027, 12, 31)),
        ),
    )
    d_full_repl = evaluate(
        req,
        EvaluationContext(
            agreements=(
                _ag(
                    (g_old, g_new),
                    relations=(
                        RelationRecord(
                            "r-rep",
                            "ag-1",
                            "rv-1",
                            "replaces",
                            "g-new",
                            "g-old",
                            effective_from=ResolvedDate(date(2027, 1, 1)),
                        ),
                    ),
                ),
            )
        ),
    )
    assert d_full_repl.outcome == "NOT_PERMITTED"
    assert d_full_repl.reason_codes == ("NO_GRANT_FOR_DATES",)

    # Decision #3: partially replaced grant -> EXPIRED / LICENCE_ENDED after truncation.
    d_part_repl = evaluate(
        _req(start=date(2027, 3, 1), end=date(2027, 3, 31)),
        EvaluationContext(
            agreements=(
                _ag(
                    (g_old, g_new),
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
    )
    assert d_part_repl.outcome == "EXPIRED"
    assert d_part_repl.covered_until == date(2027, 3, 15)
    assert d_part_repl.reason_codes == ("LICENCE_ENDED",)

    # Ordered NONE filter chain: brand -> usage -> channel -> territory -> not_yet_active -> dates.
    assert evaluate(
        req, EvaluationContext(agreements=(_ag((g,), brand_id="other"),))
    ).reason_codes == ("BRAND_NOT_LICENSED",)
    assert evaluate(
        req, EvaluationContext(agreements=(_ag((_rec("u", _usage(usage_values=("organic",))),)),))
    ).reason_codes == ("USAGE_TYPE_NOT_GRANTED",)
    assert evaluate(
        req, EvaluationContext(agreements=(_ag((_rec("c", _usage(channel_values=("youtube",))),)),))
    ).reason_codes == ("CHANNEL_NOT_GRANTED",)
    assert evaluate(req, EvaluationContext(agreements=(_ag((g_ae,)),))).reason_codes == (
        "TERRITORY_NOT_GRANTED",
    )
    g_future = _rec(
        "g-fut",
        _usage(
            start=StartSpec(kind="fixed", on_date=date(2027, 6, 1)),
            end=EndSpec(kind="fixed", on_date=date(2027, 12, 31)),
        ),
    )
    assert evaluate(req, EvaluationContext(agreements=(_ag((g_future,)),))).reason_codes == (
        "NOT_YET_ACTIVE",
    )

    # One-day gap between ended grant and future grant:
    # EXPIRED / LICENCE_ENDED beats NOT_YET_ACTIVE.
    g_before = _rec(
        "g-bef",
        _usage(
            start=StartSpec(kind="fixed", on_date=date(2027, 1, 1)),
            end=EndSpec(kind="fixed", on_date=date(2027, 3, 10)),
        ),
    )
    g_after = _rec(
        "g-aft",
        _usage(
            start=StartSpec(kind="fixed", on_date=date(2027, 3, 12)),
            end=EndSpec(kind="fixed", on_date=date(2027, 3, 31)),
        ),
    )
    d_gap = evaluate(req, EvaluationContext(agreements=(_ag((g_before, g_after)),)))
    assert d_gap.atoms[1].state == "EXPIRED"
    assert d_gap.atoms[1].reason_codes == ("LICENCE_ENDED",)
    assert d_gap.covered_until == date(2027, 3, 10)


def test_editing_decision_2_and_covered_until_preserved() -> None:
    req = _req(edits=("crop",))

    # No overlapping usage grant: editing prohibit cannot independently deny;
    # returns EDIT_NOT_GRANTED.
    e_proh = _rec("ep", _edit(effect="prohibit", edits=("crop",)))
    d_no_grant = evaluate(req, EvaluationContext(agreements=(_ag((e_proh,)),)))
    assert d_no_grant.edit_checks[0].state == "NONE"
    assert d_no_grant.edit_checks[0].reason_codes == ("EDIT_NOT_GRANTED",)

    # Editing failure does NOT erase valid usage covered_until!
    g_full = _rec("g1", _usage())
    d_edit_deny = evaluate(req, EvaluationContext(agreements=(_ag((g_full, e_proh)),)))
    assert d_edit_deny.outcome == "NOT_PERMITTED"
    assert d_edit_deny.edit_checks[0].state == "DENY"
    assert d_edit_deny.covered_until == date(2027, 3, 31)

    # Unresolved unrelated usage window does NOT erase resolved coverage for editing.
    e_allow = _rec("ea", _edit(effect="allow", edits=("crop",)))
    g_unres = _rec(
        "g-unres",
        _usage(
            start=StartSpec(kind="anchor", anchor="delivery"),
            end=EndSpec(kind="duration", anchor="licence_start", months=6),
        ),
    )
    d_mixed = evaluate(req, EvaluationContext(agreements=(_ag((g_full, g_unres, e_allow)),)))
    assert d_mixed.edit_checks[0].state == "ALLOW"
    assert d_mixed.edit_checks[0].inherited_grant_ids == ("g-unres", "g1")

    # Gap between inherited windows is preserved (never filled by min/max).
    g_left = _rec(
        "g-left",
        _usage(
            start=StartSpec(kind="fixed", on_date=date(2027, 3, 1)),
            end=EndSpec(kind="fixed", on_date=date(2027, 3, 10)),
        ),
    )
    g_right = _rec(
        "g-right",
        _usage(
            start=StartSpec(kind="fixed", on_date=date(2027, 3, 12)),
            end=EndSpec(kind="fixed", on_date=date(2027, 3, 31)),
        ),
    )
    d_edit_gap = evaluate(req, EvaluationContext(agreements=(_ag((g_left, g_right, e_allow)),)))
    assert [(ec.start, ec.end, ec.state) for ec in d_edit_gap.edit_checks] == [
        (date(2027, 3, 1), date(2027, 3, 10), "ALLOW"),
        (date(2027, 3, 11), date(2027, 3, 11), "NONE"),
        (date(2027, 3, 12), date(2027, 3, 31), "ALLOW"),
    ]
    assert d_edit_gap.covered_until == date(2027, 3, 10)

    # Editing contradicts triggers CONFLICT; multiple edit types evaluated independently.
    e_other = _rec("eo", _edit(effect="allow", edits=("ai_modify",)))
    d_edit_con = evaluate(
        _req(edits=("crop", "ai_modify")),
        EvaluationContext(
            agreements=(
                _ag(
                    (g_full, e_allow, e_other),
                    relations=(RelationRecord("rc", "ag-1", "rv-1", "contradicts", "ea", "eo"),),
                ),
            )
        ),
    )
    ec_by_edit = {ec.edit: ec for ec in d_edit_con.edit_checks}
    assert ec_by_edit["crop"].state == "CONFLICT"
    assert ec_by_edit["ai_modify"].state == "CONFLICT"
    assert d_edit_con.covered_until == date(2027, 3, 31)

    # No resolved cover + unresolved relevant grant window -> UNKNOWN (never ALLOW).
    d_unres = evaluate(req, EvaluationContext(agreements=(_ag((g_unres, e_allow)),)))
    assert d_unres.edit_checks[0].state == "UNKNOWN"
    assert d_unres.edit_checks[0].reason_codes == ("ANCHOR_DATE_MISSING",)

    # Editing exception_to (in-scope) suppresses prohibition.
    ag_exc = _ag(
        (e_proh, e_allow),
        relations=(RelationRecord("re", "ag-1", "rv-1", "exception_to", "ea", "ep"),),
    )
    d_exc = evaluate(
        req,
        EvaluationContext(
            agreements=(
                _ag(
                    (g_full, e_proh, e_allow),
                    relations=(RelationRecord("re", "ag-1", "rv-1", "exception_to", "ea", "ep"),),
                ),
            )
        ),
    )
    assert ag_exc.terms  # sanity
    assert d_exc.outcome == "PERMITTED_UNDER_RECORDED_TERMS"
    assert d_exc.edit_checks[0].state == "ALLOW"


def test_partial_coverage_blueprint_example_and_determinism() -> None:
    g_in = _rec(
        "g-in",
        _usage(
            territory_codes=("IN",),
            start=StartSpec(kind="fixed", on_date=date(2027, 3, 1)),
            end=EndSpec(kind="fixed", on_date=date(2027, 3, 15)),
        ),
    )
    ctx = EvaluationContext(agreements=(_ag((g_in,)),))

    # Blueprint Sec. 15 example: IN + AE, 1-31 Mar -> NOT_PERMITTED, covered_until=None.
    d_both = evaluate(_req(territories=("IN", "AE")), ctx)
    assert d_both.outcome == "NOT_PERMITTED"
    assert d_both.covered_until is None
    assert "TERRITORY_NOT_GRANTED" in d_both.reason_codes

    # Without AE -> EXPIRED, covered_until=2027-03-15.
    d_in = evaluate(_req(territories=("IN",)), ctx)
    assert d_in.outcome == "EXPIRED"
    assert d_in.covered_until == date(2027, 3, 15)

    # Repeat-call determinism.
    assert evaluate(_req(territories=("IN",)), ctx) == d_in
    assert d_in.rights_version_ids == ("rv-1",)
    assert len(d_in.inputs_hash) == 64
    assert d_in.engine_version == "2.0.0"


def test_evaluate_defensive_and_editing_branch_coverage() -> None:
    import pytest

    from app.rights_engine.evaluate import (
        DateSegment,
        _dim_match,
        _evaluate_edit_segment,
    )
    from app.rights_engine.matching import TermMatchResult, resolve_agreement_windows

    with pytest.raises(ValueError, match="must not precede"):
        DateSegment(start=date(2027, 4, 1), end=date(2027, 3, 1))

    # Non-unclear category_states entry does not trigger CATEGORY_UNCLEAR.
    d_pres = evaluate(
        _req(),
        EvaluationContext(
            agreements=(_ag((_rec("g1", _usage()),), category_states=(("usage", "present"),)),)
        ),
    )
    assert d_pres.outcome == "PERMITTED_UNDER_RECORDED_TERMS"

    # atomise_segments ignores unpublished agreement when called directly.
    assert atomise_segments(_req(), EvaluationContext(agreements=(_ag(rv_id=None),))) == (
        DateSegment(start=date(2027, 3, 1), end=date(2027, 3, 31)),
    )

    # Disjoint met intervals + revocation before/after met interval.
    ap_disjoint = (
        ApprovalRecord("ap1", "k", "h", "met", date(2027, 3, 1), date(2027, 3, 5)),
        ApprovalRecord("ap2", "k", "h", "met", date(2027, 3, 10), date(2027, 3, 15)),
        ApprovalRecord("ap3", "k", "h", "revoked", date(2027, 3, 7), date(2027, 3, 8)),
        ApprovalRecord("ap4", "k", "h", "revoked", date(2027, 3, 11), date(2027, 3, 12)),
    )
    ok_d, _ = evaluate_approvals_on_segment(
        "k", "h", date(2027, 3, 1), date(2027, 3, 15), ap_disjoint
    )
    assert ok_d is False

    # _dim_match raises when dimension missing.
    fake = TermMatchResult(
        "t",
        "k",
        "ag",
        "rv",
        "h",
        "usage",
        "grant",
        "clear_match",
        (),
        (),
        (),
        (),
        None,
        (),
        (),
        (),
        (),
        True,
    )
    with pytest.raises(ValueError, match="Missing dimension match"):
        _dim_match(fake, "channel")

    # Unmet ApprovalTerm PLUS grant with precondition collects grant approval traces.
    g_pre = _rec(
        "gp",
        _usage(preconditions=(Precondition(kind="payment", description="Paid"),)),
    )
    ap_t = _rec(
        "apt",
        ApprovalTerm(
            category="approval",
            scope=Scope(
                usage_types=UsageTypes(state="stated", values=("paid",)),
                channels=Channels(state="stated", values=("instagram",)),
            ),
            approver=Text(state="stated", value="A"),
            method=Text(state="stated", value="E"),
        ),
    )
    ap_gr = ApprovalRecord(
        "ap-gr", g_pre.term_key, g_pre.payload_hash, "met", date(2027, 3, 1), date(2027, 3, 31)
    )
    d_cond_tr = evaluate(
        _req(), EvaluationContext(agreements=(_ag((g_pre, ap_t)),), approvals=(ap_gr,))
    )
    assert d_cond_tr.outcome == "REQUIRES_REVIEW"
    assert d_cond_tr.atoms[0].approvals

    # Pre-start agreement termination produces AGREEMENT_TERMINATED.
    d_pre_term = evaluate(
        _req(),
        EvaluationContext(
            agreements=(
                _ag(
                    (_rec("g1", _usage()),),
                    termination=TerminationSpec(state="confirmed", effective_on=date(2027, 1, 1)),
                ),
            )
        ),
    )
    assert d_pre_term.outcome == "EXPIRED"
    assert d_pre_term.reason_codes == ("AGREEMENT_TERMINATED",)

    # Direct _evaluate_edit_segment skips unpublished agreement and handles
    # editing conflicts and unknowns.
    ag_unpub = _ag(rv_id=None)
    assert (
        _evaluate_edit_segment(
            "crop",
            DateSegment(date(2027, 3, 1), date(2027, 3, 31)),
            _req(edits=("crop",)),
            EvaluationContext(agreements=(ag_unpub,)),
            {},
        ).state
        == "NONE"
    )

    g1 = _rec("g1", _usage())
    ea = _rec("ea", _edit(effect="allow", edits=("crop",)))
    ep = _rec("ep", _edit(effect="prohibit", edits=("crop",)))
    ep_unc = _rec("epu", _edit(effect="prohibit", edit_state="unclear"))
    ea_unc = _rec("eau", _edit(effect="allow", edit_state="unclear"))
    ag_both = _ag((g1, ea, ep))
    d_ec1 = evaluate(_req(edits=("crop",)), EvaluationContext(agreements=(ag_both,)))
    assert d_ec1.edit_checks[0].state == "CONFLICT"

    ag_p_aunc = _ag((g1, ep, ea_unc))
    d_ec2 = evaluate(_req(edits=("crop",)), EvaluationContext(agreements=(ag_p_aunc,)))
    assert d_ec2.edit_checks[0].state == "CONFLICT"

    ag_a_punc = _ag((g1, ea, ep_unc))
    d_ec3 = evaluate(_req(edits=("crop",)), EvaluationContext(agreements=(ag_a_punc,)))
    assert d_ec3.edit_checks[0].state == "UNKNOWN"

    # Out-of-brand editing exception_to skipped; possible editing exception_to keeps uncertainty.
    ag_out_exc = _ag(
        (
            _rec("gb", _usage(), ag="ag-b", rv="rv-b"),
            _rec("epb", _edit(effect="prohibit", edits=("crop",)), ag="ag-b", rv="rv-b"),
            _rec("eab", _edit(effect="allow", edits=("crop",)), ag="ag-b", rv="rv-b"),
        ),
        ag_id="ag-b",
        brand_id="brand-b",
        rv_id="rv-b",
        relations=(RelationRecord("reb", "ag-b", "rv-b", "exception_to", "eab", "epb"),),
    )
    d_out_exc = evaluate(_req(edits=("crop",)), EvaluationContext(agreements=(ag_out_exc,)))
    assert d_out_exc.edit_checks[0].state == "DENY"

    ag_pos_exc = _ag(
        (g1, ep, ea_unc),
        relations=(RelationRecord("rpe", "ag-1", "rv-1", "exception_to", "eau", "ep"),),
    )
    d_pos_exc = evaluate(_req(edits=("crop",)), EvaluationContext(agreements=(ag_pos_exc,)))
    assert d_pos_exc.edit_checks[0].state == "CONFLICT"

    # Out-of-brand editing contradicts skipped; non-conflicting contradicts ignored.
    ag_out_con = _ag(
        (
            _rec("gb", _usage(), ag="ag-b", rv="rv-b"),
            _rec("epb", _edit(effect="prohibit", edits=("crop",)), ag="ag-b", rv="rv-b"),
            _rec("eab", _edit(effect="allow", edits=("crop",)), ag="ag-b", rv="rv-b"),
        ),
        ag_id="ag-b",
        brand_id="brand-b",
        rv_id="rv-b",
        relations=(RelationRecord("rcb", "ag-b", "rv-b", "contradicts", "eab", "epb"),),
    )
    d_out_con = evaluate(_req(edits=("crop",)), EvaluationContext(agreements=(ag_out_con,)))
    assert d_out_con.edit_checks[0].state == "DENY"

    ag_non_con = _ag(
        (g1, ea, _rec("ea2", _edit(effect="allow", edits=("crop",)))),
        relations=(RelationRecord("rnc", "ag-1", "rv-1", "contradicts", "ea", "ea2"),),
    )
    d_non_con = evaluate(_req(edits=("crop",)), EvaluationContext(agreements=(ag_non_con,)))
    assert d_non_con.edit_checks[0].state == "ALLOW"

    # Sanity usage of resolve_agreement_windows import.
    assert resolve_agreement_windows(ag_both)[0]

    # Perpetual window + unresolved replacement + non-ownership unclear category +
    # editing ownership review + usage relations skipped + cannot_match edit exception.
    from app.rights_engine.dates import UnresolvedDate

    g_perp = _rec("gp1", _usage(end=EndSpec(kind="perpetual")))
    p_u = _rec("pu", _usage(effect="prohibition"))
    own_rev = _rec(
        "own-r",
        OwnershipTerm(category="ownership", kind="joint", details=Text(state="stated", value="J")),
    )
    e_no_match = _rec("enm", _edit(effect="allow", edits=("audio",)))
    ag_extra = _ag(
        (g_perp, p_u, own_rev, ep, e_no_match),
        category_states=(("exclusivity", "unclear"),),
        relations=(
            RelationRecord(
                "r-ur",
                "ag-1",
                "rv-1",
                "replaces",
                "gp1",
                "pu",
                effective_from=UnresolvedDate(reason="UNCLEAR_TERM"),
            ),
            RelationRecord("r-ue", "ag-1", "rv-1", "exception_to", "enm", "ep"),
            RelationRecord("r-uc", "ag-1", "rv-1", "contradicts", "gp1", "pu"),
        ),
    )
    d_extra = evaluate(_req(edits=("crop",)), EvaluationContext(agreements=(ag_extra,)))
    assert d_extra.outcome == "REQUIRES_REVIEW"

    # Separate edit check with OwnershipTerm + no EditingTerm triggers Rule 9 OWNERSHIP_REVIEW.
    g_fin = _rec("gf", _usage())
    d_edit_own = evaluate(
        _req(edits=("crop",)), EvaluationContext(agreements=(_ag((g_fin, own_rev)),))
    )
    assert d_edit_own.edit_checks[0].state == "UNKNOWN"
    assert d_edit_own.edit_checks[0].reason_codes == ("OWNERSHIP_REVIEW",)

    # Separate usage exception_to relation skipped cleanly during editing check.
    ag_u_exc = _ag(
        (g_fin, p_u),
        relations=(RelationRecord("r-u-exc", "ag-1", "rv-1", "exception_to", "gf", "pu"),),
    )
    d_u_exc = evaluate(_req(edits=("crop",)), EvaluationContext(agreements=(ag_u_exc,)))
    assert d_u_exc.edit_checks[0].state == "NONE"

    # Perpetual window alone (resolved) hits atomise_segments perpetual end skip cleanly.
    assert atomise_segments(_req(), EvaluationContext(agreements=(_ag((g_perp,)),))) == (
        DateSegment(date(2027, 3, 1), date(2027, 3, 31)),
    )

    # Hit ownership!=unclear and non-overlapping usage_type/channel grant in editing check.
    g_org = _rec("g-org", _usage(usage_values=("organic",)))
    d_cov_final = evaluate(
        _req(edits=("crop",)),
        EvaluationContext(
            agreements=(
                _ag(
                    (g_org,),
                    category_states=(("ownership", "present"),),
                ),
            )
        ),
    )
    assert d_cov_final.outcome == "NOT_PERMITTED"
    assert d_cov_final.edit_checks[0].state == "NONE"
