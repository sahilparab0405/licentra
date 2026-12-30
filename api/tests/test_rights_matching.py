from dataclasses import FrozenInstanceError
from datetime import UTC, date, datetime

import pytest

from app.rights_engine.dates import (
    AnchorDates,
    EmptyWindow,
    ResolvedDate,
    ResolvedWindow,
    TerminationSpec,
    UnresolvedWindow,
)
from app.rights_engine.matching import (
    AgreementInput,
    ApprovalRecord,
    EvaluationContext,
    RelationRecord,
    RelationValidationError,
    TermRecord,
    UsageAtom,
    UsageRequest,
    canonical_inputs_json,
    combine_match_kinds,
    contradicts_is_conflict,
    inputs_hash,
    is_term_in_brand_scope,
    match_atom,
    match_channel,
    match_edit_type,
    match_territory,
    match_usage_type,
    match_window,
    relevant_editing_windows,
    resolve_agreement_windows,
)
from app.rights_engine.territories import ISO_3166_1_ALPHA_2_CODES
from app.rights_engine.types import (
    ApprovalTerm,
    Channels,
    EditingTerm,
    EditTypes,
    EndSpec,
    OwnershipTerm,
    Scope,
    StartSpec,
    Territory,
    Text,
    UsageTerm,
    UsageTypes,
)


def _usage_term(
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
    )


def _term_rec(
    term_id: str,
    term: UsageTerm | EditingTerm | ApprovalTerm | OwnershipTerm,
    *,
    agreement_id: str = "ag-1",
    rights_version_id: str = "rv-1",
    payload_hash: str | None = None,
    evidence_refs: tuple[str, ...] = ("ev-1",),
) -> TermRecord:
    return TermRecord(
        term_id=term_id,
        term_key=f"key-{term_id}",
        agreement_id=agreement_id,
        rights_version_id=rights_version_id,
        payload_hash=payload_hash or f"hash-{term_id}",
        term=term,
        evidence_refs=evidence_refs,
    )


def _atom(
    *,
    territory: str = "IN",
    start: date = date(2027, 3, 1),
    end: date = date(2027, 3, 31),
    usage_type: str = "paid",
    channel: str = "instagram",
) -> UsageAtom:
    return UsageAtom(
        territory=territory,
        start=start,
        end=end,
        usage_type=usage_type,  # type: ignore[arg-type]
        channel=channel,  # type: ignore[arg-type]
    )


def test_usage_request_validation_worldwide_and_immutability() -> None:
    req = UsageRequest(
        brand_id="brand-a",
        usage_type="paid",
        channel="instagram",
        territories=("in", "ae"),
        start=date(2027, 3, 1),
        end=date(2027, 3, 31),
        edits=("crop", "caption"),
    )
    assert req.territories == ("IN", "AE")
    assert req.expanded_territories() == ("AE", "IN")

    ww = UsageRequest(
        brand_id="brand-a",
        usage_type="organic",
        channel="youtube",
        territories="WORLDWIDE",
        start=date(2027, 1, 1),
        end=date(2027, 1, 1),
    )
    assert ww.territories == "WORLDWIDE"
    assert ww.expanded_territories() == tuple(sorted(ISO_3166_1_ALPHA_2_CODES))

    with pytest.raises(FrozenInstanceError):
        req.brand_id = "brand-b"  # type: ignore[misc]

    # Reject mixed WORLDWIDE inside tuple, invalid/whitespace codes, duplicates, empty, bad dates.
    for bad_territories in (
        ("WORLDWIDE",),
        ("IN", "WORLDWIDE"),
        (),
        ("ZZ",),
        (" in",),
        ("in", "IN"),
        "IN",
        ["IN"],
    ):
        with pytest.raises(ValueError):
            UsageRequest(
                brand_id="brand-a",
                usage_type="paid",
                channel="instagram",
                territories=bad_territories,  # type: ignore[arg-type]
                start=date(2027, 1, 1),
                end=date(2027, 1, 2),
            )

    with pytest.raises(ValueError, match="calendar date"):
        UsageRequest(
            brand_id="brand-a",
            usage_type="paid",
            channel="instagram",
            territories=("IN",),
            start=datetime(2027, 1, 1, 0, 0, tzinfo=UTC),
            end=date(2027, 1, 2),
        )
    with pytest.raises(ValueError, match="must not precede"):
        UsageRequest(
            brand_id="brand-a",
            usage_type="paid",
            channel="instagram",
            territories=("IN",),
            start=date(2027, 2, 1),
            end=date(2027, 1, 31),
        )
    with pytest.raises(ValueError, match="Duplicate edit"):
        UsageRequest(
            brand_id="brand-a",
            usage_type="paid",
            channel="instagram",
            territories=("IN",),
            start=date(2027, 1, 1),
            end=date(2027, 1, 2),
            edits=("crop", "crop"),
        )


def test_dimension_matchers_clear_possible_and_cannot() -> None:
    # Usage type: organic never implies paid/whitelisted.
    assert match_usage_type(UsageTypes(state="stated", values=("paid",)), "paid").match == (
        "clear_match"
    )
    assert match_usage_type(UsageTypes(state="stated", values=("organic",)), "paid").match == (
        "cannot_match"
    )
    assert match_usage_type(UsageTypes(state="unstated"), "paid").match == "possible_match"
    assert match_usage_type(UsageTypes(state="unclear"), "paid").match == "possible_match"

    # Channel including "all".
    assert match_channel(Channels(state="stated", values=("all",)), "tiktok").match == "clear_match"
    assert (
        match_channel(Channels(state="stated", values=("all", "instagram")), "youtube").match
        == "clear_match"
    )
    assert match_channel(Channels(state="stated", values=("instagram",)), "youtube").match == (
        "cannot_match"
    )
    assert match_channel(Channels(state="unclear"), "instagram").match == "possible_match"

    # Territory include, worldwide_except, unstated, unclear.
    assert match_territory(
        Territory(state="stated", mode="include", codes=("in",)), "IN"
    ).match == ("clear_match")
    assert (
        match_territory(Territory(state="stated", mode="include", codes=("IN",)), "AE").match
        == "cannot_match"
    )
    assert (
        match_territory(
            Territory(state="stated", mode="worldwide_except", codes=("us",)), "IN"
        ).match
        == "clear_match"
    )
    assert (
        match_territory(
            Territory(state="stated", mode="worldwide_except", codes=("us",)), "US"
        ).match
        == "cannot_match"
    )
    assert (
        match_territory(Territory(state="stated", mode="worldwide_except", codes=()), "AE").match
        == "clear_match"
    )
    assert match_territory(Territory(state="unstated"), "IN").match == "possible_match"

    # Edit type.
    assert match_edit_type(EditTypes(state="stated", values=("crop",)), "crop").match == (
        "clear_match"
    )
    assert match_edit_type(EditTypes(state="stated", values=("crop",)), "ai_modify").match == (
        "cannot_match"
    )
    assert match_edit_type(EditTypes(state="unclear"), "crop").match == "possible_match"

    # Windows: resolved, perpetual, partial overlap, ended, not yet active, empty, unresolved.
    win = ResolvedWindow(start=date(2027, 2, 1), end=date(2027, 4, 30))
    assert match_window(win, date(2027, 3, 1), date(2027, 3, 31)).match == "clear_match"
    assert match_window(win, date(2027, 1, 1), date(2027, 1, 31)).reason == "WINDOW_NOT_YET_ACTIVE"
    assert match_window(win, date(2027, 5, 1), date(2027, 5, 31)).reason == "WINDOW_ENDED"
    assert match_window(win, date(2027, 4, 15), date(2027, 5, 15)).match == "possible_match"
    assert (
        match_window(
            ResolvedWindow(date(2027, 1, 1), None), date(2029, 1, 1), date(2029, 1, 2)
        ).match
        == "clear_match"
    )
    assert (
        match_window(
            EmptyWindow("AGREEMENT_TERMINATED", date(2027, 1, 1)),
            date(2027, 3, 1),
            date(2027, 3, 2),
        ).reason
        == "AGREEMENT_TERMINATED"
    )
    assert (
        match_window(
            EmptyWindow("REPLACED", date(2027, 1, 1)), date(2027, 3, 1), date(2027, 3, 2)
        ).reason
        == "REPLACED"
    )
    assert (
        match_window(
            UnresolvedWindow("ANCHOR_DATE_MISSING"), date(2027, 3, 1), date(2027, 3, 2)
        ).reason
        == "ANCHOR_DATE_MISSING"
    )

    # Combining: definite exclusion overrides uncertainty; uncertainty overrides clear match.
    combo_cannot = (
        match_usage_type(UsageTypes(state="unclear"), "paid"),
        match_channel(Channels(state="stated", values=("youtube",)), "instagram"),
    )
    assert combine_match_kinds(combo_cannot) == "cannot_match"

    combo_possible = (
        match_usage_type(UsageTypes(state="stated", values=("paid",)), "paid"),
        match_channel(Channels(state="unclear"), "instagram"),
    )
    assert combine_match_kinds(combo_possible) == "possible_match"


def test_brand_scoping_and_approval_term_matching() -> None:
    same_brand = AgreementInput(
        agreement_id="ag-a",
        brand_id="brand-a",
        rights_version_id="rv-a",
        terms=(
            _term_rec(
                "u-grant",
                _usage_term(effect="grant"),
                agreement_id="ag-a",
                rights_version_id="rv-a",
            ),
            _term_rec(
                "u-proh",
                _usage_term(effect="prohibition"),
                agreement_id="ag-a",
                rights_version_id="rv-a",
            ),
            _term_rec(
                "e-allow",
                EditingTerm(
                    category="editing",
                    effect="allow",
                    edits=EditTypes(state="stated", values=("crop",)),
                    scope=Scope(
                        usage_types=UsageTypes(state="stated", values=("paid",)),
                        channels=Channels(state="stated", values=("instagram",)),
                    ),
                ),
                agreement_id="ag-a",
                rights_version_id="rv-a",
            ),
            _term_rec(
                "e-proh",
                EditingTerm(
                    category="editing",
                    effect="prohibit",
                    edits=EditTypes(state="stated", values=("ai_modify",)),
                    scope=Scope(
                        usage_types=UsageTypes(state="stated", values=("paid",)),
                        channels=Channels(state="stated", values=("instagram",)),
                    ),
                ),
                agreement_id="ag-a",
                rights_version_id="rv-a",
            ),
            _term_rec(
                "ap-clear",
                ApprovalTerm(
                    category="approval",
                    scope=Scope(
                        usage_types=UsageTypes(state="stated", values=("paid",)),
                        channels=Channels(state="stated", values=("instagram",)),
                    ),
                    approver=Text(state="stated", value="Creator"),
                    method=Text(state="stated", value="Email"),
                ),
                agreement_id="ag-a",
                rights_version_id="rv-a",
            ),
            _term_rec(
                "ap-unclear",
                ApprovalTerm(
                    category="approval",
                    scope=Scope(
                        usage_types=UsageTypes(state="stated", values=("paid",)),
                        channels=Channels(state="stated", values=("instagram",)),
                    ),
                    approver=Text(state="stated", value="Creator"),
                    method=Text(state="unclear"),
                ),
                agreement_id="ag-a",
                rights_version_id="rv-a",
            ),
            _term_rec(
                "own-joint",
                OwnershipTerm(
                    category="ownership",
                    kind="joint",
                    details=Text(state="stated", value="Joint IP"),
                ),
                agreement_id="ag-a",
                rights_version_id="rv-a",
            ),
        ),
    )

    for rec in same_brand.terms:
        assert is_term_in_brand_scope(same_brand, rec.term, "brand-a") is True

    # Under advertiser brand-b: grants/allows/approvals out of scope;
    # prohibitions and ownership stay in scope.
    by_id = {r.term_id: r.term for r in same_brand.terms}
    assert is_term_in_brand_scope(same_brand, by_id["u-grant"], "brand-b") is False
    assert is_term_in_brand_scope(same_brand, by_id["e-allow"], "brand-b") is False
    assert is_term_in_brand_scope(same_brand, by_id["ap-clear"], "brand-b") is False
    assert is_term_in_brand_scope(same_brand, by_id["u-proh"], "brand-b") is True
    assert is_term_in_brand_scope(same_brand, by_id["e-proh"], "brand-b") is True
    assert is_term_in_brand_scope(same_brand, by_id["own-joint"], "brand-b") is True

    res = match_atom(
        _atom(), EvaluationContext(agreements=(same_brand,)), advertiser_brand_id="brand-a"
    )
    ap_by_id = {item.term_id: item for item in res.approval_matches}
    assert ap_by_id["ap-clear"].match == "clear_match"
    assert ap_by_id["ap-unclear"].match == "possible_match"
    assert ap_by_id["ap-unclear"].uncertain_dimensions == ("method",)
    assert res.ownership_matches[0].match == "possible_match"
    assert res.ownership_matches[0].reasons == ("OWNERSHIP_JOINT",)


def test_relation_validation_rejects_invalid_structures() -> None:
    t1 = _term_rec("t1", _usage_term(effect="grant"))
    t2 = _term_rec("t2", _usage_term(effect="grant"))
    p1 = _term_rec("p1", _usage_term(effect="prohibition"))
    t_other = _term_rec(
        "t-other", _usage_term(effect="grant"), agreement_id="ag-2", rights_version_id="rv-2"
    )

    # Missing endpoint.
    with pytest.raises(RelationValidationError, match="missing"):
        AgreementInput(
            agreement_id="ag-1",
            brand_id="brand-a",
            rights_version_id="rv-1",
            terms=(t1,),
            relations=(RelationRecord("r1", "ag-1", "rv-1", "replaces", "t1", "missing"),),
        )

    # Cross-agreement relation.
    with pytest.raises(RelationValidationError, match="agreement"):
        AgreementInput(
            agreement_id="ag-1",
            brand_id="brand-a",
            rights_version_id="rv-1",
            terms=(t1,),
            relations=(RelationRecord("r1", "ag-2", "rv-2", "replaces", "t1", t_other.term_id),),
        )

    # Self-loop.
    with pytest.raises(RelationValidationError, match="Self-loop"):
        AgreementInput(
            agreement_id="ag-1",
            brand_id="brand-a",
            rights_version_id="rv-1",
            terms=(t1,),
            relations=(RelationRecord("r1", "ag-1", "rv-1", "contradicts", "t1", "t1"),),
        )

    # Cycle (2-step and 3-step).
    t3 = _term_rec("t3", _usage_term(effect="grant"))
    with pytest.raises(RelationValidationError, match="Cycle"):
        AgreementInput(
            agreement_id="ag-1",
            brand_id="brand-a",
            rights_version_id="rv-1",
            terms=(t1, t2, t3),
            relations=(
                RelationRecord("r1", "ag-1", "rv-1", "replaces", "t1", "t2"),
                RelationRecord("r2", "ag-1", "rv-1", "replaces", "t2", "t3"),
                RelationRecord("r3", "ag-1", "rv-1", "replaces", "t3", "t1"),
            ),
        )

    # exception_to must have opposite effects.
    with pytest.raises(RelationValidationError, match="opposite effects"):
        AgreementInput(
            agreement_id="ag-1",
            brand_id="brand-a",
            rights_version_id="rv-1",
            terms=(t1, t2),
            relations=(RelationRecord("r1", "ag-1", "rv-1", "exception_to", "t1", "t2"),),
        )

    # Valid exception_to passes; effective_from rejected on non-replaces.
    with pytest.raises(RelationValidationError, match="only valid for 'replaces'"):
        RelationRecord(
            "r1",
            "ag-1",
            "rv-1",
            "exception_to",
            "t1",
            "p1",
            effective_from=ResolvedDate(date(2027, 6, 1)),
        )
    AgreementInput(
        agreement_id="ag-1",
        brand_id="brand-a",
        rights_version_id="rv-1",
        terms=(t1, p1),
        relations=(RelationRecord("r1", "ag-1", "rv-1", "exception_to", "t1", "p1"),),
    )


def test_exception_contradicts_and_replacement_semantics() -> None:
    # Clear exception suppresses base prohibition; possible exception retains both with uncertainty.
    base_proh = _term_rec("p-base", _usage_term(effect="prohibition"), evidence_refs=("ev-p",))
    exc_clear = _term_rec("g-clear", _usage_term(effect="grant"), evidence_refs=("ev-g1",))
    exc_possible = _term_rec(
        "g-poss",
        _usage_term(effect="grant", channel_state="unclear"),
        evidence_refs=("ev-g2",),
    )
    ag_clear = AgreementInput(
        agreement_id="ag-1",
        brand_id="brand-a",
        rights_version_id="rv-1",
        terms=(base_proh, exc_clear),
        relations=(RelationRecord("r-exc", "ag-1", "rv-1", "exception_to", "g-clear", "p-base"),),
    )
    res_clear = match_atom(
        _atom(), EvaluationContext(agreements=(ag_clear,)), advertiser_brand_id="brand-a"
    )
    by_id = {item.term_id: item for item in res_clear.usage_matches}
    assert by_id["p-base"].suppressed_by_exception_ids == ("r-exc",)
    assert by_id["p-base"].uncertain_exception_ids == ()
    assert by_id["p-base"].evidence_refs == ("ev-p",)
    assert "r-exc" in by_id["p-base"].relation_ids

    ag_poss = AgreementInput(
        agreement_id="ag-1",
        brand_id="brand-a",
        rights_version_id="rv-1",
        terms=(base_proh, exc_possible),
        relations=(RelationRecord("r-exc-p", "ag-1", "rv-1", "exception_to", "g-poss", "p-base"),),
    )
    res_poss = match_atom(
        _atom(), EvaluationContext(agreements=(ag_poss,)), advertiser_brand_id="brand-a"
    )
    by_id_p = {item.term_id: item for item in res_poss.usage_matches}
    assert by_id_p["p-base"].suppressed_by_exception_ids == ()
    assert by_id_p["p-base"].uncertain_exception_ids == ("r-exc-p",)
    assert "exception" in by_id_p["p-base"].uncertain_dimensions
    assert by_id_p["g-poss"].match == "possible_match"

    # contradicts truth table (Decision #5).
    assert contradicts_is_conflict("clear_match", "clear_match") is False
    assert contradicts_is_conflict("cannot_match", "cannot_match") is False
    assert contradicts_is_conflict("clear_match", "cannot_match") is True
    assert contradicts_is_conflict("cannot_match", "clear_match") is True
    assert contradicts_is_conflict("possible_match", "clear_match") is True
    assert contradicts_is_conflict("possible_match", "cannot_match") is True
    assert contradicts_is_conflict("possible_match", "possible_match") is True

    g_yes = _term_rec("g-yes", _usage_term(effect="grant"))
    g_no = _term_rec("g-no", _usage_term(effect="grant", territory_codes=("AE",)))
    ag_contra = AgreementInput(
        agreement_id="ag-1",
        brand_id="brand-a",
        rights_version_id="rv-1",
        terms=(g_yes, g_no),
        relations=(RelationRecord("r-con", "ag-1", "rv-1", "contradicts", "g-yes", "g-no"),),
    )
    res_con = match_atom(
        _atom(), EvaluationContext(agreements=(ag_contra,)), advertiser_brand_id="brand-a"
    )
    assert len(res_con.contradictions) == 1
    assert res_con.contradictions[0].is_conflict is True
    assert res_con.contradictions[0].from_term_match.match == "clear_match"
    assert res_con.contradictions[0].to_term_match.match == "cannot_match"

    # Unresolved replacement marks BOTH old and new terms uncertain while preserving provenance.
    old_g = _term_rec("old", _usage_term(effect="grant"), evidence_refs=("ev-old", "ev-old-2"))
    new_g = _term_rec(
        "new",
        _usage_term(
            effect="grant",
            start=StartSpec(kind="anchor", anchor="first_publication"),
            end=EndSpec(kind="duration", anchor="licence_start", months=12),
        ),
        evidence_refs=("ev-new",),
    )
    ag_repl = AgreementInput(
        agreement_id="ag-1",
        brand_id="brand-a",
        rights_version_id="rv-1",
        anchors=AnchorDates(),  # missing first_publication
        terms=(old_g, new_g),
        relations=(RelationRecord("r-rep", "ag-1", "rv-1", "replaces", "new", "old"),),
    )
    res_repl = match_atom(
        _atom(), EvaluationContext(agreements=(ag_repl,)), advertiser_brand_id="brand-a"
    )
    assert len(res_repl.replacements) == 1
    assert res_repl.replacements[0].relation_id == "r-rep"
    assert res_repl.replacements[0].is_unresolved is True
    r_by_id = {item.term_id: item for item in res_repl.usage_matches}
    assert r_by_id["old"].match == "possible_match"
    assert r_by_id["new"].match == "possible_match"
    assert "replacement" in r_by_id["old"].uncertain_dimensions
    assert "replacement" in r_by_id["new"].uncertain_dimensions
    assert r_by_id["old"].evidence_refs == ("ev-old", "ev-old-2")


def test_editing_windows_inherit_relevant_grants_without_gap_filling() -> None:
    g1 = _term_rec(
        "g1",
        _usage_term(
            start=StartSpec(kind="fixed", on_date=date(2027, 1, 1)),
            end=EndSpec(kind="fixed", on_date=date(2027, 1, 31)),
        ),
    )
    g2 = _term_rec(
        "g2",
        _usage_term(
            start=StartSpec(kind="fixed", on_date=date(2027, 2, 2)),
            end=EndSpec(kind="fixed", on_date=date(2027, 3, 1)),
        ),
    )
    g_other = _term_rec(
        "g-other",
        _usage_term(
            usage_values=("organic",),
            start=StartSpec(kind="fixed", on_date=date(2027, 2, 1)),
            end=EndSpec(kind="fixed", on_date=date(2027, 2, 1)),
        ),
    )
    ag = AgreementInput(
        agreement_id="ag-1",
        brand_id="brand-a",
        rights_version_id="rv-1",
        termination=TerminationSpec(state="not_terminated"),
        terms=(g1, g2, g_other),
    )
    states, _ = resolve_agreement_windows(ag)
    windows = relevant_editing_windows(ag, states, usage_type="paid", channel="instagram")
    # Gap on 2027-02-01 is preserved; non-overlapping organic grant is excluded.
    assert windows == (
        ResolvedWindow(start=date(2027, 1, 1), end=date(2027, 1, 31)),
        ResolvedWindow(start=date(2027, 2, 2), end=date(2027, 3, 1)),
    )


def test_canonical_inputs_hash_stability_sensitivity_and_evidence_order() -> None:
    t1 = _term_rec("t1", _usage_term(effect="grant"), evidence_refs=("ev-first", "ev-second"))
    t2 = _term_rec("t2", _usage_term(effect="prohibition"), evidence_refs=("ev-p",))
    ap1 = ApprovalRecord(
        approval_id="ap-1",
        term_key=t1.term_key,
        payload_hash=t1.payload_hash,
        status="met",
        valid_from=date(2027, 1, 1),
        valid_to=date(2027, 6, 30),
    )
    ap2 = ApprovalRecord(
        approval_id="ap-2",
        term_key=t1.term_key,
        payload_hash=t1.payload_hash,
        status="revoked",
        valid_from=date(2027, 3, 1),
        valid_to=date(2027, 3, 15),
    )
    ag1 = AgreementInput(
        agreement_id="ag-1",
        brand_id="brand-a",
        rights_version_id="rv-1",
        category_states=(("usage", "present"), ("approval", "confirmed_absent")),
        terms=(t1, t2),
    )
    ag2 = AgreementInput(
        agreement_id="ag-2",
        brand_id="brand-b",
        rights_version_id=None,
    )

    req_a = UsageRequest(
        brand_id="brand-a",
        usage_type="paid",
        channel="instagram",
        territories=("IN", "AE"),
        start=date(2027, 3, 1),
        end=date(2027, 3, 31),
        edits=("cutdown", "crop"),
    )
    ctx_a = EvaluationContext(agreements=(ag1, ag2), approvals=(ap1, ap2))

    # Reorder agreements, terms, category_states, approvals, request territories, and edits.
    ag1_reordered = AgreementInput(
        agreement_id="ag-1",
        brand_id="brand-a",
        rights_version_id="rv-1",
        category_states=(("approval", "confirmed_absent"), ("usage", "present")),
        terms=(t2, t1),
    )
    req_b = UsageRequest(
        brand_id="brand-a",
        usage_type="paid",
        channel="instagram",
        territories=("ae", "in"),
        start=date(2027, 3, 1),
        end=date(2027, 3, 31),
        edits=("crop", "cutdown"),
    )
    ctx_b = EvaluationContext(agreements=(ag2, ag1_reordered), approvals=(ap2, ap1))

    assert canonical_inputs_json(req_a, ctx_a) == canonical_inputs_json(req_b, ctx_b)
    h1 = inputs_hash(req_a, ctx_a)
    assert len(h1) == 64
    assert h1 == inputs_hash(req_b, ctx_b)

    # Evidence order IS semantically preserved and changes the hash.
    t1_swapped_ev = _term_rec(
        "t1", _usage_term(effect="grant"), evidence_refs=("ev-second", "ev-first")
    )
    ag1_ev = AgreementInput(
        agreement_id="ag-1",
        brand_id="brand-a",
        rights_version_id="rv-1",
        category_states=ag1.category_states,
        terms=(t1_swapped_ev, t2),
    )
    assert (
        inputs_hash(req_a, EvaluationContext(agreements=(ag1_ev, ag2), approvals=(ap1, ap2))) != h1
    )

    # Meaningful request change alters the hash.
    req_changed = UsageRequest(
        brand_id="brand-a",
        usage_type="whitelisted",
        channel="instagram",
        territories=("IN", "AE"),
        start=date(2027, 3, 1),
        end=date(2027, 3, 31),
        edits=("crop", "cutdown"),
    )
    assert inputs_hash(req_changed, ctx_a) != h1


def test_out_of_brand_exception_does_not_suppress_in_scope_prohibition() -> None:
    p_base = _term_rec(
        "p-base",
        _usage_term(effect="prohibition"),
        agreement_id="ag-a",
        rights_version_id="rv-a",
    )
    g_exc = _term_rec(
        "g-exc",
        _usage_term(effect="grant"),
        agreement_id="ag-a",
        rights_version_id="rv-a",
    )
    agreement = AgreementInput(
        agreement_id="ag-a",
        brand_id="brand-a",
        rights_version_id="rv-a",
        terms=(p_base, g_exc),
        relations=(RelationRecord("r-exc", "ag-a", "rv-a", "exception_to", "g-exc", "p-base"),),
    )
    ctx = EvaluationContext(agreements=(agreement,))
    atom = _atom()

    first = match_atom(atom, ctx, advertiser_brand_id="brand-b")
    second = match_atom(atom, ctx, advertiser_brand_id="brand-b")
    assert first == second

    by_id = {item.term_id: item for item in first.usage_matches}
    assert by_id["p-base"].brand_in_scope is True
    assert by_id["g-exc"].brand_in_scope is False
    assert by_id["p-base"].suppressed_by_exception_ids == ()
    assert by_id["p-base"].uncertain_exception_ids == ()


def test_contradicts_skips_pair_when_either_endpoint_out_of_brand_scope() -> None:
    p_in = _term_rec(
        "p-in",
        _usage_term(effect="prohibition"),
        agreement_id="ag-a",
        rights_version_id="rv-a",
    )
    g_out = _term_rec(
        "g-out",
        _usage_term(effect="grant", territory_codes=("AE",)),
        agreement_id="ag-a",
        rights_version_id="rv-a",
    )
    agreement = AgreementInput(
        agreement_id="ag-a",
        brand_id="brand-a",
        rights_version_id="rv-a",
        terms=(p_in, g_out),
        relations=(RelationRecord("r-con", "ag-a", "rv-a", "contradicts", "g-out", "p-in"),),
    )
    ctx = EvaluationContext(agreements=(agreement,))
    atom = _atom()

    res_b = match_atom(atom, ctx, advertiser_brand_id="brand-b")
    assert res_b.contradictions == ()

    res_a = match_atom(atom, ctx, advertiser_brand_id="brand-a")
    assert len(res_a.contradictions) == 1
    assert res_a.contradictions[0].is_conflict is True


def test_matching_validation_and_edge_branches() -> None:
    from app.rights_engine.matching import validate_relations

    ut_g = _usage_term(effect="grant")
    ut_p = _usage_term(effect="prohibition")
    t1 = _term_rec("t1", ut_g)
    t2 = _term_rec("t2", ut_g)
    t_other_ag = _term_rec("t3", ut_g, agreement_id="ag-2", rights_version_id="rv-1")
    t_other_rv = _term_rec("t4", ut_g, agreement_id="ag-1", rights_version_id="rv-2")

    with pytest.raises(ValueError, match="non-blank string"):
        UsageRequest("   ", "paid", "instagram", ("IN",), date(2027, 1, 1), date(2027, 1, 2))
    with pytest.raises(ValueError, match="Invalid usage_type"):
        UsageRequest("b", "bogus", "instagram", ("IN",), date(2027, 1, 1), date(2027, 1, 2))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Invalid channel"):
        UsageRequest("b", "paid", "all", ("IN",), date(2027, 1, 1), date(2027, 1, 2))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="edits must be a tuple"):
        UsageRequest(
            "b",
            "paid",
            "instagram",
            ("IN",),
            date(2027, 1, 1),
            date(2027, 1, 2),
            ["crop"],  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="Invalid edit type"):
        UsageRequest(
            "b",
            "paid",
            "instagram",
            ("IN",),
            date(2027, 1, 1),
            date(2027, 1, 2),
            ("bogus",),  # type: ignore[arg-type]
        )

    # UsageRequest rejects non-ISO region keys if REGION_EXPANSIONS has one.
    from types import MappingProxyType

    from app.rights_engine import territories as territories_mod

    old_regions = territories_mod.REGION_EXPANSIONS
    territories_mod.REGION_EXPANSIONS = MappingProxyType({"ZZREG": frozenset({"IN"})})
    try:
        with pytest.raises(ValueError, match="ISO alpha-2"):
            UsageRequest("b", "paid", "instagram", ("ZZREG",), date(2027, 1, 1), date(2027, 1, 2))
        with pytest.raises(ValueError, match="ISO alpha-2"):
            UsageAtom("ZZREG", date(2027, 1, 1), date(2027, 1, 2), "paid", "instagram")
        with pytest.raises(ValueError, match="ISO alpha-2"):
            match_territory(Territory(state="stated", mode="include", codes=("IN",)), "ZZREG")
    finally:
        territories_mod.REGION_EXPANSIONS = old_regions

    with pytest.raises(ValueError, match="validated T09-B Term"):
        TermRecord("x", "kx", "ag-1", "rv-1", "hx", "not-a-term")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="tuple of non-blank"):
        TermRecord("x", "kx", "ag-1", "rv-1", "hx", ut_g, ["ev"])  # type: ignore[arg-type]

    with pytest.raises(RelationValidationError, match="Invalid relation kind"):
        RelationRecord("r", "ag-1", "rv-1", "bogus", "t1", "t2")  # type: ignore[arg-type]
    with pytest.raises(RelationValidationError, match="ResolvedDate, UnresolvedDate"):
        RelationRecord("r", "ag-1", "rv-1", "replaces", "t1", "t2", effective_from="bad")  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="Invalid approval status"):
        ApprovalRecord("ap", "k", "h", "bogus", date(2027, 1, 1), date(2027, 1, 2))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="must not precede"):
        ApprovalRecord("ap", "k", "h", "met", date(2027, 2, 1), date(2027, 1, 1))

    # validate_relations direct branches.
    with pytest.raises(RelationValidationError, match="Duplicate term_id"):
        validate_relations((t1, t1), ())
    with pytest.raises(RelationValidationError, match="Duplicate relation_id"):
        validate_relations(
            (t1, t2),
            (
                RelationRecord("r1", "ag-1", "rv-1", "replaces", "t1", "t2"),
                RelationRecord("r1", "ag-1", "rv-1", "replaces", "t1", "t2"),
            ),
        )
    with pytest.raises(RelationValidationError, match="rights version"):
        validate_relations(
            (t1, t2),
            (RelationRecord("r1", "ag-1", "rv-2", "replaces", "t1", "t2"),),
            rights_version_id="rv-1",
        )
    with pytest.raises(RelationValidationError, match="missing from_term_id"):
        validate_relations(
            (t2,), (RelationRecord("r1", "ag-1", "rv-1", "replaces", "missing", "t2"),)
        )
    with pytest.raises(RelationValidationError, match="Cross-agreement"):
        validate_relations(
            (t1, t_other_ag), (RelationRecord("r1", "ag-1", "rv-1", "replaces", "t1", "t3"),)
        )
    with pytest.raises(RelationValidationError, match="different rights versions"):
        validate_relations(
            (t1, t_other_rv), (RelationRecord("r1", "ag-1", "rv-1", "replaces", "t1", "t4"),)
        )
    own_t = _term_rec(
        "own",
        OwnershipTerm(category="ownership", kind="joint", details=Text(state="stated", value="J")),
    )
    with pytest.raises(RelationValidationError, match="same category"):
        validate_relations(
            (t1, own_t), (RelationRecord("r1", "ag-1", "rv-1", "exception_to", "t1", "own"),)
        )
    # Diamond DAG hits already-visited node (state == 2) without raising cycle.
    t_a = _term_rec("a", ut_g)
    t_b = _term_rec("b", ut_g)
    t_c = _term_rec("c", ut_g)
    t_d = _term_rec("d", ut_g)
    validate_relations(
        (t_a, t_b, t_c, t_d),
        (
            RelationRecord("r1", "ag-1", "rv-1", "replaces", "a", "b"),
            RelationRecord("r2", "ag-1", "rv-1", "replaces", "a", "c"),
            RelationRecord("r3", "ag-1", "rv-1", "replaces", "b", "d"),
            RelationRecord("r4", "ag-1", "rv-1", "replaces", "c", "d"),
        ),
    )

    # AgreementInput validation branches.
    with pytest.raises(ValueError, match="bool"):
        AgreementInput("ag-1", "b", "rv-1", has_unreviewed_document="no")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="AnchorDates"):
        AgreementInput("ag-1", "b", "rv-1", anchors="bad")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="TerminationSpec"):
        AgreementInput("ag-1", "b", "rv-1", termination="bad")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="tuple of \\(category, state\\)"):
        AgreementInput("ag-1", "b", "rv-1", category_states=[("usage", "present")])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="2-tuple"):
        AgreementInput("ag-1", "b", "rv-1", category_states=(("usage",),))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Invalid category"):
        AgreementInput("ag-1", "b", "rv-1", category_states=(("bogus", "present"),))
    with pytest.raises(ValueError, match="Invalid category state"):
        AgreementInput("ag-1", "b", "rv-1", category_states=(("usage", "bogus"),))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Duplicate category"):
        AgreementInput(
            "ag-1", "b", "rv-1", category_states=(("usage", "present"), ("usage", "unclear"))
        )
    with pytest.raises(ValueError, match="terms must be a tuple"):
        AgreementInput("ag-1", "b", "rv-1", terms=[t1])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="relations must be a tuple"):
        AgreementInput("ag-1", "b", "rv-1", relations=[])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="published rights_version_id"):
        AgreementInput("ag-1", "b", None, terms=(t1,))
    with pytest.raises(ValueError, match="Each terms item"):
        AgreementInput("ag-1", "b", "rv-1", terms=("bad",))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="belongs to agreement"):
        AgreementInput("ag-1", "b", "rv-1", terms=(t_other_ag,))
    with pytest.raises(ValueError, match="belongs to rights version"):
        AgreementInput("ag-1", "b", "rv-1", terms=(t_other_rv,))
    with pytest.raises(ValueError, match="Duplicate term_id"):
        AgreementInput("ag-1", "b", "rv-1", terms=(t1, t1))
    dup_key = TermRecord("t2", t1.term_key, "ag-1", "rv-1", "h2", ut_g)
    with pytest.raises(ValueError, match="Duplicate term_key"):
        AgreementInput("ag-1", "b", "rv-1", terms=(t1, dup_key))
    with pytest.raises(RelationValidationError, match="Each relations item"):
        AgreementInput("ag-1", "b", "rv-1", terms=(t1,), relations=("bad",))  # type: ignore[arg-type]

    # EvaluationContext validation branches.
    ag1 = AgreementInput("ag-1", "b", "rv-1", terms=(t1, t2))
    ag_dup_term = AgreementInput(
        "ag-2",
        "b",
        "rv-2",
        terms=(_term_rec("t1", ut_g, agreement_id="ag-2", rights_version_id="rv-2"),),
    )
    rel1 = RelationRecord("r-dup", "ag-1", "rv-1", "replaces", "t1", "t2")
    ag_r1 = AgreementInput("ag-1", "b", "rv-1", terms=(t1, t2), relations=(rel1,))
    t_x = _term_rec("tx", ut_g, agreement_id="ag-2", rights_version_id="rv-2")
    t_y = _term_rec("ty", ut_g, agreement_id="ag-2", rights_version_id="rv-2")
    ag_r2 = AgreementInput(
        "ag-2",
        "b",
        "rv-2",
        terms=(t_x, t_y),
        relations=(RelationRecord("r-dup", "ag-2", "rv-2", "replaces", "tx", "ty"),),
    )
    ap1 = ApprovalRecord("ap-1", "k", "h", "met", date(2027, 1, 1), date(2027, 1, 2))
    with pytest.raises(ValueError, match="agreements must be a tuple"):
        EvaluationContext(agreements=[ag1])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="approvals must be a tuple"):
        EvaluationContext(approvals=[ap1])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Each agreements item"):
        EvaluationContext(agreements=("bad",))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Duplicate agreement_id"):
        EvaluationContext(agreements=(ag1, ag1))
    with pytest.raises(ValueError, match="Duplicate global term_id"):
        EvaluationContext(agreements=(ag1, ag_dup_term))
    with pytest.raises(RelationValidationError, match="Duplicate global relation_id"):
        EvaluationContext(agreements=(ag_r1, ag_r2))
    with pytest.raises(ValueError, match="Each approvals item"):
        EvaluationContext(approvals=("bad",))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Duplicate approval_id"):
        EvaluationContext(approvals=(ap1, ap1))

    # UsageAtom validation branches.
    with pytest.raises(ValueError, match="must not precede"):
        UsageAtom("IN", date(2027, 2, 1), date(2027, 1, 1), "paid", "instagram")
    with pytest.raises(ValueError, match="Invalid usage_type"):
        UsageAtom("IN", date(2027, 1, 1), date(2027, 1, 2), "bogus", "instagram")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Invalid channel"):
        UsageAtom("IN", date(2027, 1, 1), date(2027, 1, 2), "paid", "all")  # type: ignore[arg-type]

    # match_window inverted range, replaces on non-windowed term, relevant_editing_windows edges,
    # and match_atom skipping unpublished agreement.
    with pytest.raises(ValueError, match="must not precede"):
        match_window(
            ResolvedWindow(date(2027, 1, 1), date(2027, 1, 2)), date(2027, 2, 1), date(2027, 1, 1)
        )
    ag_edit_repl = AgreementInput(
        "ag-e",
        "b",
        "rv-e",
        terms=(
            _term_rec(
                "u-un",
                _usage_term(start=StartSpec(kind="unstated")),
                agreement_id="ag-e",
                rights_version_id="rv-e",
            ),
            _term_rec(
                "u-p",
                _usage_term(effect="prohibition"),
                agreement_id="ag-e",
                rights_version_id="rv-e",
            ),
            _term_rec(
                "e-old",
                EditingTerm(
                    category="editing",
                    effect="allow",
                    edits=EditTypes(state="stated", values=("crop",)),
                    scope=Scope(
                        usage_types=UsageTypes(state="stated", values=("paid",)),
                        channels=Channels(state="stated", values=("instagram",)),
                    ),
                ),
                agreement_id="ag-e",
                rights_version_id="rv-e",
            ),
            _term_rec(
                "e-new",
                EditingTerm(
                    category="editing",
                    effect="allow",
                    edits=EditTypes(state="stated", values=("crop",)),
                    scope=Scope(
                        usage_types=UsageTypes(state="stated", values=("paid",)),
                        channels=Channels(state="stated", values=("instagram",)),
                    ),
                ),
                agreement_id="ag-e",
                rights_version_id="rv-e",
            ),
        ),
        relations=(
            RelationRecord("re", "ag-e", "rv-e", "replaces", "e-new", "e-old"),
            RelationRecord("ru", "ag-e", "rv-e", "replaces", "u-un", "u-p"),
        ),
    )
    states, repls = resolve_agreement_windows(ag_edit_repl)
    assert any(r.is_unresolved for r in repls)
    assert states["u-un"].window is not None
    # Remove u-un window entry to hit defensive `state is not None` branch.
    states_partial = {k: v for k, v in states.items() if k != "u-un"}
    assert (
        relevant_editing_windows(
            ag_edit_repl, states_partial, usage_type="paid", channel="instagram"
        )
        == ()
    )

    # Match unpublished agreement directly via match_atom.
    ag_unpub = AgreementInput("ag-u", "b", None)
    assert (
        match_atom(
            _atom(), EvaluationContext(agreements=(ag_unpub,)), advertiser_brand_id="b"
        ).usage_matches
        == ()
    )
    # Ensure ut_p referenced cleanly.
    assert ut_p.effect == "prohibition"

    # Cover remaining branches: _term_effect(non-usage), default resolved replaces,
    # unresolved replaces on resolved new term, ExclusivityTerm window, unresolved termination,
    # cannot_match exception_to, and UnresolvedDate canonical serialization.
    from app.rights_engine.dates import UnresolvedDate
    from app.rights_engine.matching import _term_effect
    from app.rights_engine.types import ExclusivityTerm

    excl_term = ExclusivityTerm(
        category="exclusivity",
        restricted_party="creator",
        competitor_categories=Text(state="stated", value="Skincare"),
        territory=Territory(state="stated", mode="include", codes=("IN",)),
        start=StartSpec(kind="fixed", on_date=date(2027, 1, 1)),
        end=EndSpec(kind="fixed", on_date=date(2027, 12, 31)),
    )
    assert _term_effect(excl_term) is None

    ag_cov = AgreementInput(
        agreement_id="ag-cov",
        brand_id="brand-a",
        rights_version_id="rv-cov",
        termination=TerminationSpec(state="unresolved"),
        terms=(
            _term_rec(
                "g-old",
                _usage_term(effect="grant"),
                agreement_id="ag-cov",
                rights_version_id="rv-cov",
            ),
            _term_rec(
                "g-new",
                _usage_term(
                    effect="grant", start=StartSpec(kind="fixed", on_date=date(2027, 6, 1))
                ),
                agreement_id="ag-cov",
                rights_version_id="rv-cov",
            ),
            _term_rec(
                "g-res",
                _usage_term(
                    effect="grant", start=StartSpec(kind="fixed", on_date=date(2027, 1, 1))
                ),
                agreement_id="ag-cov",
                rights_version_id="rv-cov",
            ),
            _term_rec(
                "p-base",
                _usage_term(effect="prohibition"),
                agreement_id="ag-cov",
                rights_version_id="rv-cov",
            ),
            _term_rec(
                "g-no-exc",
                _usage_term(effect="grant", territory_codes=("AE",)),
                agreement_id="ag-cov",
                rights_version_id="rv-cov",
            ),
            TermRecord(
                "ex-1",
                "key-ex-1",
                "ag-cov",
                "rv-cov",
                "hash-ex-1",
                excl_term,
                ("ev-1",),
            ),
        ),
        relations=(
            RelationRecord("r-def", "ag-cov", "rv-cov", "replaces", "g-new", "g-old"),
            RelationRecord(
                "r-unr",
                "ag-cov",
                "rv-cov",
                "replaces",
                "g-res",
                "p-base",
                effective_from=ResolvedDate(date(2027, 2, 1)),
            ),
            RelationRecord("r-exc-no", "ag-cov", "rv-cov", "exception_to", "g-no-exc", "p-base"),
        ),
    )
    ag_unr_repl = AgreementInput(
        agreement_id="ag-ur",
        brand_id="brand-a",
        rights_version_id="rv-ur",
        terms=(
            _term_rec(
                "u-old",
                _usage_term(effect="grant"),
                agreement_id="ag-ur",
                rights_version_id="rv-ur",
            ),
            _term_rec(
                "u-new",
                _usage_term(effect="grant"),
                agreement_id="ag-ur",
                rights_version_id="rv-ur",
            ),
        ),
        relations=(
            RelationRecord(
                "r-ur",
                "ag-ur",
                "rv-ur",
                "replaces",
                "u-new",
                "u-old",
                effective_from=UnresolvedDate(reason="UNCLEAR_TERM"),
            ),
        ),
    )
    ctx_cov = EvaluationContext(agreements=(ag_cov, ag_unr_repl))
    res_cov = match_atom(_atom(), ctx_cov, advertiser_brand_id="brand-a")
    by_cov = {m.term_id: m for m in res_cov.usage_matches}
    assert "termination" in by_cov["g-old"].uncertain_dimensions
    assert "replacement" in by_cov["u-new"].uncertain_dimensions
    assert by_cov["p-base"].suppressed_by_exception_ids == ()
    assert "unresolved" in canonical_inputs_json(
        UsageRequest("brand-a", "paid", "instagram", ("IN",), date(2027, 3, 1), date(2027, 3, 2)),
        ctx_cov,
    )
