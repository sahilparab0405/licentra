from dataclasses import FrozenInstanceError
from datetime import date

import pytest

from app.rights_engine.dates import TerminationSpec
from app.rights_engine.evaluate import (
    ENGINE_VERSION,
    AtomTrace,
    Decision,
    ReasonCode,
    TermProvenance,
    evaluate,
)
from app.rights_engine.explain import (
    PLATFORM_AUTHORISATION_NOTICE,
    RequiredAction,
    explain,
)
from app.rights_engine.matching import (
    AgreementInput,
    EvaluationContext,
    TermRecord,
    UsageRequest,
)
from app.rights_engine.types import (
    Channels,
    EditingTerm,
    EditTypes,
    EndSpec,
    Scope,
    StartSpec,
    Territory,
    UsageTerm,
    UsageTypes,
)

_ALL_REASON_CODES: dict[ReasonCode, RequiredAction | None] = {
    "NO_LINKED_AGREEMENT": None,
    "NO_PUBLISHED_RIGHTS": "REVIEW_DOCUMENT",
    "UNREVIEWED_DOCUMENT": "REVIEW_DOCUMENT",
    "CATEGORY_UNCLEAR": "REVIEW_DOCUMENT",
    "CONFLICTING_TERMS": "RESOLVE_CONFLICT",
    "EXPLICIT_PROHIBITION": None,
    "UNCLEAR_TERM": "REVIEW_DOCUMENT",
    "ANCHOR_DATE_MISSING": "RECORD_ANCHOR_DATE",
    "PRECONDITION_UNMET": "OBTAIN_APPROVAL",
    "OWNERSHIP_REVIEW": "REVIEW_DOCUMENT",
    "LICENCE_ENDED": "REQUEST_EXTENSION",
    "AGREEMENT_TERMINATED": "REQUEST_EXTENSION",
    "BRAND_NOT_LICENSED": "REQUEST_EXTENSION",
    "USAGE_TYPE_NOT_GRANTED": "REQUEST_EXTENSION",
    "CHANNEL_NOT_GRANTED": "REQUEST_EXTENSION",
    "TERRITORY_NOT_GRANTED": "REQUEST_EXTENSION",
    "NOT_YET_ACTIVE": None,
    "NO_GRANT_FOR_DATES": "REQUEST_EXTENSION",
    "EDIT_NOT_GRANTED": "REQUEST_EXTENSION",
}


def _req(
    *,
    usage_type: str = "paid",
    territories: tuple[str, ...] = ("IN",),
    start: date = date(2027, 3, 1),
    end: date = date(2027, 3, 31),
    edits: tuple[str, ...] = (),
) -> UsageRequest:
    return UsageRequest(
        brand_id="brand-a",
        usage_type=usage_type,  # type: ignore[arg-type]
        channel="instagram",
        territories=territories,
        start=start,
        end=end,
        edits=edits,  # type: ignore[arg-type]
    )


def _grant(
    term_id: str = "g1",
    *,
    ag: str = "ag-1",
    rv: str = "rv-1",
    effect: str = "grant",
    usage_values: tuple[str, ...] = ("paid",),
    territory_codes: tuple[str, ...] = ("IN",),
    start: date = date(2027, 1, 1),
    end: date = date(2027, 12, 31),
    ev: tuple[str, ...] = ("ev-1",),
) -> TermRecord:
    return TermRecord(
        term_id=term_id,
        term_key=f"key-{term_id}",
        agreement_id=ag,
        rights_version_id=rv,
        payload_hash=f"hash-{term_id}",
        term=UsageTerm(
            category="usage",
            effect=effect,  # type: ignore[arg-type]
            scope=Scope(
                usage_types=UsageTypes(state="stated", values=usage_values),  # type: ignore[arg-type]
                channels=Channels(state="stated", values=("instagram",)),
            ),
            territory=Territory(state="stated", mode="include", codes=territory_codes),
            start=StartSpec(kind="fixed", on_date=start),
            end=EndSpec(kind="fixed", on_date=end),
        ),
        evidence_refs=ev,
    )


def test_all_19_reason_codes_and_all_6_required_actions() -> None:
    req = _req()
    seen_actions: set[RequiredAction] = set()

    for code, expected_action in _ALL_REASON_CODES.items():
        decision = Decision(
            outcome="REQUIRES_REVIEW",
            reason_codes=(code,),
            atoms=(),
            edit_checks=(),
            covered_until=None,
            rights_version_ids=("rv-1",),
            inputs_hash="0" * 64,
            engine_version=ENGINE_VERSION,
        )
        exp = explain(decision, req)
        assert len(exp.reason_explanations) == 1
        item = exp.reason_explanations[0]
        assert item.code == code
        assert item.message.strip() != ""
        assert item.is_primary is True
        assert item.action == expected_action
        if expected_action is None:
            assert exp.required_actions == ()
        else:
            assert exp.required_actions == (expected_action,)
            seen_actions.add(expected_action)

    # Whitelisted triggers the 6th RequiredAction literal.
    wh_exp = explain(
        Decision("PERMITTED_UNDER_RECORDED_TERMS", (), (), (), None, ("rv-1",), "0" * 64, "2.0.0"),
        _req(usage_type="whitelisted"),
    )
    assert "CONFIRM_PLATFORM_AUTHORISATION" in wh_exp.required_actions
    seen_actions.add("CONFIRM_PLATFORM_AUTHORISATION")

    assert seen_actions == {
        "REQUEST_EXTENSION",
        "OBTAIN_APPROVAL",
        "RECORD_ANCHOR_DATE",
        "REVIEW_DOCUMENT",
        "RESOLVE_CONFLICT",
        "CONFIRM_PLATFORM_AUTHORISATION",
    }

    # Unknown reason code and outcome raise ValueError (never silent fallback).
    with pytest.raises(ValueError, match="Unknown reason code"):
        explain(
            Decision("REQUIRES_REVIEW", ("NOT_A_CODE",), (), (), None, (), "0" * 64, "2.0.0"),  # type: ignore[arg-type]
            req,
        )
    with pytest.raises(ValueError, match="Unknown decision outcome"):
        explain(
            Decision("PARTLY_PERMITTED", (), (), (), None, (), "0" * 64, "2.0.0"),  # type: ignore[arg-type]
            req,
        )


def test_all_four_outcomes_and_whitelisted_on_every_outcome() -> None:
    expected_outcomes = (
        "PERMITTED_UNDER_RECORDED_TERMS",
        "NOT_PERMITTED",
        "REQUIRES_REVIEW",
        "EXPIRED",
    )
    headlines: set[str] = set()
    for outcome in expected_outcomes:
        dec = Decision(outcome, (), (), (), None, ("rv-1",), "a" * 64, ENGINE_VERSION)  # type: ignore[arg-type]

        exp_paid = explain(dec, _req(usage_type="paid"))
        assert exp_paid.outcome == outcome
        assert exp_paid.notices == ()
        assert "CONFIRM_PLATFORM_AUTHORISATION" not in exp_paid.required_actions
        assert "partly permitted" not in exp_paid.summary.lower()
        assert "not legal advice" in exp_paid.summary.lower()
        headlines.add(exp_paid.headline)

        exp_wl = explain(dec, _req(usage_type="whitelisted"))
        assert exp_wl.outcome == outcome
        assert exp_wl.notices == (PLATFORM_AUTHORISATION_NOTICE,)
        assert "does not extend contractual rights" in exp_wl.notices[0]
        assert "not tracked in the MVP" in exp_wl.notices[0]
        assert exp_wl.required_actions == ("CONFIRM_PLATFORM_AUTHORISATION",)

    assert len(headlines) == 4


def test_primary_secondary_ordering_and_agreement_terminated_precedence() -> None:
    prov_t = TermProvenance("g1", "k1", "ag-1", "rv-1", "h1", ("ev-term",), (), ())
    prov_e = TermProvenance("g2", "k2", "ag-2", "rv-2", "h2", ("ev-end",), (), ())
    dec = Decision(
        outcome="EXPIRED",
        reason_codes=("AGREEMENT_TERMINATED", "LICENCE_ENDED"),
        atoms=(
            AtomTrace(
                territory="IN",
                start=date(2027, 3, 1),
                end=date(2027, 3, 31),
                state="EXPIRED",
                reason_codes=("AGREEMENT_TERMINATED", "LICENCE_ENDED"),
                provenance=(prov_t, prov_e),
                approvals=(),
            ),
        ),
        edit_checks=(),
        covered_until=None,
        rights_version_ids=("rv-1", "rv-2"),
        inputs_hash="b" * 64,
        engine_version=ENGINE_VERSION,
    )
    exp = explain(dec, _req())
    assert [(r.code, r.is_primary) for r in exp.reason_explanations] == [
        ("AGREEMENT_TERMINATED", True),
        ("LICENCE_ENDED", False),
    ]
    assert exp.required_actions == ("REQUEST_EXTENSION",)  # deduplicated
    assert exp.coverage[0].agreement_ids == ("ag-1", "ag-2")
    assert exp.coverage[0].evidence_refs == ("ev-term", "ev-end")

    # DENY is primary over CONFLICT.
    dec_deny = Decision(
        outcome="NOT_PERMITTED",
        reason_codes=("CONFLICTING_TERMS", "EXPLICIT_PROHIBITION"),
        atoms=(
            AtomTrace(
                "IN", date(2027, 3, 1), date(2027, 3, 31), "DENY", ("EXPLICIT_PROHIBITION",), (), ()
            ),
            AtomTrace(
                "AE",
                date(2027, 3, 1),
                date(2027, 3, 31),
                "CONFLICT",
                ("CONFLICTING_TERMS",),
                (),
                (),
            ),
        ),
        edit_checks=(),
        covered_until=None,
        rights_version_ids=("rv-1",),
        inputs_hash="c" * 64,
        engine_version=ENGINE_VERSION,
    )
    exp_deny = explain(dec_deny, _req(territories=("IN", "AE")))
    assert [(r.code, r.is_primary) for r in exp_deny.reason_explanations] == [
        ("EXPLICIT_PROHIBITION", True),
        ("CONFLICTING_TERMS", False),
    ]
    assert exp_deny.required_actions == ("RESOLVE_CONFLICT",)


def test_partial_coverage_one_day_gap_editing_separate_and_immutability() -> None:
    g1 = _grant("g1", start=date(2027, 1, 1), end=date(2027, 3, 10), ev=("ev-g1",))
    g2 = _grant("g2", start=date(2027, 3, 12), end=date(2027, 3, 31), ev=("ev-g2",))
    e_proh = TermRecord(
        term_id="ep",
        term_key="key-ep",
        agreement_id="ag-1",
        rights_version_id="rv-1",
        payload_hash="hash-ep",
        term=EditingTerm(
            category="editing",
            effect="prohibit",
            edits=EditTypes(state="stated", values=("crop",)),
            scope=Scope(
                usage_types=UsageTypes(state="stated", values=("paid",)),
                channels=Channels(state="stated", values=("instagram",)),
            ),
        ),
        evidence_refs=("ev-ep",),
    )
    req = _req(territories=("IN",), edits=("crop",))
    ctx = EvaluationContext(
        agreements=(
            AgreementInput(
                agreement_id="ag-1",
                brand_id="brand-a",
                rights_version_id="rv-1",
                termination=TerminationSpec(state="not_terminated"),
                terms=(g1, g2, e_proh),
            ),
        )
    )
    decision = evaluate(req, ctx)
    exp1 = explain(decision, req)
    exp2 = explain(decision, req)

    assert exp1 == exp2
    assert exp1.outcome == decision.outcome == "NOT_PERMITTED"
    assert exp1.covered_until == "2027-03-10"
    assert "2027-03-10" in exp1.summary
    assert "separately from usage-date coverage" in exp1.summary
    assert "partly permitted" not in exp1.summary.lower()
    assert [(c.start, c.end, c.state) for c in exp1.coverage] == [
        ("2027-03-01", "2027-03-10", "ALLOW"),
        ("2027-03-11", "2027-03-11", "EXPIRED"),
        ("2027-03-12", "2027-03-31", "ALLOW"),
    ]
    assert [(e.start, e.end, e.state) for e in exp1.edit_explanations] == [
        ("2027-03-01", "2027-03-10", "DENY"),
        ("2027-03-11", "2027-03-11", "NONE"),
        ("2027-03-12", "2027-03-31", "DENY"),
    ]
    assert exp1.edit_explanations[0].evidence_refs == ("ev-ep",)
    assert exp1.inputs_hash == decision.inputs_hash
    assert exp1.engine_version == ENGINE_VERSION
    assert exp1.rights_version_ids == ("rv-1",)

    # Immutability check.
    with pytest.raises(FrozenInstanceError):
        exp1.outcome = "PERMITTED_UNDER_RECORDED_TERMS"  # type: ignore[misc]


def test_edit_explanation_deduplicates_evidence_refs_in_order() -> None:
    from app.rights_engine.evaluate import EditCheckResult

    p1 = TermProvenance("e1", "k1", "ag-1", "rv-1", "h1", ("ev-a", "ev-b"), (), ())
    p2 = TermProvenance("e2", "k2", "ag-1", "rv-1", "h2", ("ev-b", "ev-c"), (), ())
    dec = Decision(
        outcome="REQUIRES_REVIEW",
        reason_codes=("CONFLICTING_TERMS",),
        atoms=(),
        edit_checks=(
            EditCheckResult(
                edit="crop",
                start=date(2027, 3, 1),
                end=date(2027, 3, 31),
                state="CONFLICT",
                reason_codes=("CONFLICTING_TERMS",),
                provenance=(p1, p2),
                inherited_grant_ids=("g1",),
                inherited_windows=(),
            ),
        ),
        covered_until=None,
        rights_version_ids=("rv-1",),
        inputs_hash="d" * 64,
        engine_version=ENGINE_VERSION,
    )
    exp = explain(dec, _req(edits=("crop",)))
    assert exp.edit_explanations[0].evidence_refs == ("ev-a", "ev-b", "ev-c")
