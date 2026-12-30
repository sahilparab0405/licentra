import ast
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.rights_engine import types as rights_types
from app.rights_engine.types import (
    TERM_ADAPTER,
    ApprovalTerm,
    Channels,
    Dim,
    EditingTerm,
    EditTypes,
    EndSpec,
    ExclusivityTerm,
    ExtensionOptionTerm,
    OwnershipTerm,
    Precondition,
    Scope,
    StartSpec,
    TerminationTerm,
    Territory,
    Text,
    UsageTerm,
    UsageTypes,
)

_TYPES_PATH = Path(rights_types.__file__)


def _sample_scope() -> Scope:
    return Scope(
        usage_types=UsageTypes(state="stated", values=("paid", "organic")),
        channels=Channels(state="stated", values=("instagram", "youtube")),
    )


def _all_seven_terms() -> list[Any]:
    scope = _sample_scope()
    return [
        UsageTerm(
            category="usage",
            effect="grant",
            scope=scope,
            territory=Territory(state="stated", mode="include", codes=("in", "ae")),
            start=StartSpec(kind="anchor", anchor="first_publication", months=0, days=0),
            end=EndSpec(kind="duration", anchor="licence_start", months=12, days=0),
            preconditions=(Precondition(kind="payment", description="  Full invoice paid  "),),
            obligations=("  Credit creator handle  ",),
        ),
        EditingTerm(
            category="editing",
            effect="allow",
            edits=EditTypes(state="stated", values=("crop", "caption", "cutdown")),
            scope=scope,
        ),
        ApprovalTerm(
            category="approval",
            scope=scope,
            approver=Text(state="stated", value="  Creator manager  "),
            method=Text(state="stated", value="Written email"),
        ),
        ExclusivityTerm(
            category="exclusivity",
            restricted_party="creator",
            competitor_categories=Text(state="stated", value="Direct skincare competitors"),
            territory=Territory(state="stated", mode="worldwide_except", codes=("us",)),
            start=StartSpec(kind="fixed", on_date=date(2027, 1, 1)),
            end=EndSpec(kind="fixed", on_date=date(2027, 12, 31)),
        ),
        OwnershipTerm(
            category="ownership",
            kind="creator_retains",
            details=Text(state="unclear", note="  Draft language ambiguous  "),
        ),
        ExtensionOptionTerm(
            category="extension_option",
            holder=Text(state="stated", value="Brand"),
            extension=Text(state="stated", value="6 months"),
            notice=Text(state="unstated"),
            fee=Text(state="stated", value="50% of base fee"),
        ),
        TerminationTerm(
            category="termination",
            triggers=Text(state="stated", value="Material breach"),
            notice=Text(state="stated", value="14 days written notice"),
            post_termination=Text(state="unstated"),
        ),
    ]


def test_types_module_imports_only_stdlib_pydantic_and_territories() -> None:
    tree = ast.parse(_TYPES_PATH.read_text(encoding="utf-8"))
    allowed_roots = {"app", "datetime", "pydantic", "typing"}
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported_roots.add(node.module.split(".", 1)[0])
            if node.module.startswith("app."):
                assert node.module == "app.rights_engine.territories"
    assert imported_roots <= allowed_roots


def test_all_seven_term_categories_round_trip_and_serialize_deterministically() -> None:
    terms = _all_seven_terms()
    expected_classes = (
        UsageTerm,
        EditingTerm,
        ApprovalTerm,
        ExclusivityTerm,
        OwnershipTerm,
        ExtensionOptionTerm,
        TerminationTerm,
    )
    assert len(terms) == 7

    for term, expected_cls in zip(terms, expected_classes, strict=True):
        json_a = term.model_dump_json()
        json_b = term.model_dump_json()
        assert json_a == json_b

        restored = TERM_ADAPTER.validate_json(json_a)
        assert isinstance(restored, expected_cls)
        assert restored == term
        assert restored.model_dump_json() == json_a

    # Discriminated union rejects unknown categories.
    with pytest.raises(ValidationError):
        TERM_ADAPTER.validate_python({"category": "royalty"})


def test_models_forbid_extra_fields_and_are_immutable() -> None:
    with pytest.raises(ValidationError):
        Dim.model_validate({"state": "unstated", "unexpected": True})
    with pytest.raises(ValidationError):
        Precondition.model_validate({"kind": "payment", "description": "Paid", "amount": 100})
    with pytest.raises(ValidationError):
        StartSpec.model_validate({"kind": "fixed", "on_date": "2027-01-01", "extra": 1})
    with pytest.raises(ValidationError):
        TERM_ADAPTER.validate_python(
            {
                "category": "ownership",
                "kind": "joint",
                "details": {"state": "unstated"},
                "extra_field": "nope",
            }
        )

    dim = Text(state="stated", value="Hello")
    with pytest.raises(ValidationError):
        dim.value = "Changed"

    ut = UsageTypes(state="stated", values=("paid",))
    assert isinstance(ut.values, tuple)
    with pytest.raises(ValidationError):
        ut.values = ("organic",)


def test_dim_and_text_state_whitespace_and_blank_rules() -> None:
    # Blank optional Dim.note becomes None; non-blank note is trimmed.
    assert Dim(state="unstated", note="   ").note is None
    assert Dim(state="unstated", note="").note is None
    assert Dim(state="unclear", note="  See clause 4  ").note == "See clause 4"

    # Stated Text trims value and rejects missing or blank values.
    stated = Text(state="stated", value="  Written approval  ")
    assert stated.value == "Written approval"
    for bad_value in (None, "", "   ", "\t\n"):
        with pytest.raises(ValidationError):
            Text(state="stated", value=bad_value)

    # Unstated/unclear Text forbids any value, including empty or whitespace strings.
    for state in ("unstated", "unclear"):
        assert Text(state=state).value is None
        assert Text(state=state, value=None).value is None
        for forbidden_value in ("some text", "", "   "):
            with pytest.raises(ValidationError):
                Text(state=state, value=forbidden_value)


def test_list_dimensions_preserve_order_reject_duplicates_and_enforce_state() -> None:
    # Order preserved and all approved channels accepted (including "all").
    u = UsageTypes(state="stated", values=("whitelisted", "organic", "paid"))
    assert u.values == ("whitelisted", "organic", "paid")

    c = Channels(
        state="stated",
        values=("instagram", "facebook", "tiktok", "youtube", "website", "other", "all"),
    )
    assert c.values == ("instagram", "facebook", "tiktok", "youtube", "website", "other", "all")

    e = EditTypes(state="stated", values=("ai_modify", "crop", "caption", "cutdown", "audio"))
    assert e.values == ("ai_modify", "crop", "caption", "cutdown", "audio")

    # Unapproved channels / channel groups rejected.
    for bad_channel in ("social", "paid_social", "snapchat", "linkedin", "x", "tv"):
        with pytest.raises(ValidationError):
            Channels.model_validate({"state": "stated", "values": [bad_channel]})

    # Stated requires >= 1 value; unstated/unclear require empty values.
    with pytest.raises(ValidationError):
        UsageTypes(state="stated", values=())
    with pytest.raises(ValidationError):
        Channels(state="stated", values=())
    with pytest.raises(ValidationError):
        EditTypes(state="stated", values=())

    for non_stated in ("unstated", "unclear"):
        assert UsageTypes(state=non_stated).values == ()
        assert Channels(state=non_stated).values == ()
        assert EditTypes(state=non_stated).values == ()
        with pytest.raises(ValidationError):
            UsageTypes(state=non_stated, values=("paid",))
        with pytest.raises(ValidationError):
            Channels(state=non_stated, values=("instagram",))
        with pytest.raises(ValidationError):
            EditTypes(state=non_stated, values=("crop",))

    # Duplicates rejected.
    with pytest.raises(ValidationError, match="Duplicate"):
        UsageTypes(state="stated", values=("paid", "paid"))
    with pytest.raises(ValidationError, match="Duplicate"):
        Channels(state="stated", values=("instagram", "youtube", "instagram"))
    with pytest.raises(ValidationError, match="Duplicate"):
        EditTypes(state="stated", values=("crop", "crop"))


def test_territory_reuses_t09a_validation_and_state_rules() -> None:
    t_inc = Territory(state="stated", mode="include", codes=("ae", "IN"))
    assert t_inc.codes == ("AE", "IN")

    t_ww = Territory(state="stated", mode="worldwide_except", codes=())
    assert t_ww.mode == "worldwide_except"
    assert t_ww.codes == ()

    t_ww_ex = Territory(state="stated", mode="worldwide_except", codes=("us", "cn"))
    assert t_ww_ex.codes == ("US", "CN")

    # Stated requires mode; include requires >= 1 code.
    with pytest.raises(ValidationError):
        Territory(state="stated")
    with pytest.raises(ValidationError):
        Territory(state="stated", mode="include", codes=())

    # Unstated/unclear forbid mode and codes.
    for non_stated in ("unstated", "unclear"):
        assert Territory(state=non_stated).mode is None
        assert Territory(state=non_stated).codes == ()
        with pytest.raises(ValidationError):
            Territory(state=non_stated, mode="worldwide_except", codes=())
        with pytest.raises(ValidationError):
            Territory(state=non_stated, codes=("IN",))

    # Invalid codes, whitespace, duplicates, reserved codes, and bare strings rejected.
    for bad_codes in (
        (" in",),
        ("in", "IN"),
        ("ZZ",),
        ("XK",),
        ("EU",),
    ):
        with pytest.raises(ValidationError):
            Territory(state="stated", mode="include", codes=bad_codes)
    with pytest.raises(ValidationError):
        Territory.model_validate({"state": "stated", "mode": "include", "codes": "IN"})


def test_preconditions_and_obligations_rules() -> None:
    for kind in ("payment", "approval", "delivery", "other"):
        p = Precondition(kind=kind, description="  Required condition  ")
        assert p.kind == kind
        assert p.description == "Required condition"

    with pytest.raises(ValidationError):
        Precondition.model_validate({"kind": "insurance", "description": "Proof"})
    for blank in ("", "   ", "\n"):
        with pytest.raises(ValidationError):
            Precondition(kind="payment", description=blank)

    # UsageTerm trims obligations and rejects blank obligation entries.
    usage = _all_seven_terms()[0]
    assert usage.obligations == ("Credit creator handle",)
    with pytest.raises(ValidationError):
        UsageTerm(
            category="usage",
            effect="grant",
            scope=_sample_scope(),
            territory=Territory(state="unstated"),
            start=StartSpec(kind="unstated"),
            end=EndSpec(kind="unstated"),
            obligations=("   ",),
        )


def test_start_spec_and_end_spec_kind_rules_and_strict_offsets() -> None:
    # Valid StartSpec cases.
    assert StartSpec(kind="fixed", on_date=date(2027, 1, 15)).on_date == date(2027, 1, 15)
    assert StartSpec(kind="anchor", anchor="signature", months=1, days=15).months == 1
    assert StartSpec(kind="anchor", anchor="campaign_end", months=0, days=0).days == 0
    assert StartSpec(kind="unstated").on_date is None
    assert StartSpec(kind="unclear").anchor is None

    # Valid EndSpec cases.
    assert EndSpec(kind="fixed", on_date=date(2028, 1, 14)).on_date == date(2028, 1, 14)
    assert EndSpec(kind="duration", anchor="licence_start", months=12).months == 12
    assert EndSpec(kind="duration", anchor="first_publication", days=1).days == 1
    assert EndSpec(kind="perpetual").kind == "perpetual"
    assert EndSpec(kind="unstated").kind == "unstated"
    assert EndSpec(kind="unclear").kind == "unclear"

    # Invalid StartSpec combinations.
    invalid_starts: list[dict[str, Any]] = [
        {"kind": "fixed"},
        {"kind": "fixed", "on_date": "2027-01-01", "anchor": "signature"},
        {"kind": "fixed", "on_date": "2027-01-01", "months": 1},
        {"kind": "fixed", "on_date": "2027-01-01", "days": 2},
        {"kind": "anchor"},
        {"kind": "anchor", "anchor": "signature", "on_date": "2027-01-01"},
        {"kind": "anchor", "anchor": "licence_start"},  # licence_start is EndAnchor only
        {"kind": "anchor", "anchor": "delivery", "months": -1},
        {"kind": "anchor", "anchor": "delivery", "days": -1},
        {"kind": "anchor", "anchor": "delivery", "months": True},
        {"kind": "anchor", "anchor": "delivery", "days": False},
        {"kind": "unstated", "on_date": "2027-01-01"},
        {"kind": "unstated", "anchor": "signature"},
        {"kind": "unclear", "months": 1},
        {"kind": "unclear", "days": 1},
    ]
    for payload in invalid_starts:
        with pytest.raises(ValidationError, match="."):
            StartSpec.model_validate(payload)

    # Invalid EndSpec combinations.
    invalid_ends: list[dict[str, Any]] = [
        {"kind": "fixed"},
        {"kind": "fixed", "on_date": "2028-01-01", "anchor": "licence_start"},
        {"kind": "fixed", "on_date": "2028-01-01", "months": 1},
        {"kind": "duration", "months": 12},  # explicit anchor required
        {"kind": "duration", "anchor": "licence_start"},  # must be strictly positive
        {"kind": "duration", "anchor": "licence_start", "months": 0, "days": 0},
        {"kind": "duration", "anchor": "licence_start", "on_date": "2028-01-01", "months": 1},
        {"kind": "duration", "anchor": "licence_start", "months": -1, "days": 10},
        {"kind": "duration", "anchor": "licence_start", "months": 1, "days": -1},
        {"kind": "duration", "anchor": "licence_start", "months": True},
        {"kind": "duration", "anchor": "licence_start", "days": True},
        {"kind": "perpetual", "on_date": "2028-01-01"},
        {"kind": "perpetual", "anchor": "licence_start"},
        {"kind": "perpetual", "months": 1},
        {"kind": "unstated", "days": 1},
        {"kind": "unclear", "anchor": "signature"},
    ]
    for payload in invalid_ends:
        with pytest.raises(ValidationError, match="."):
            EndSpec.model_validate(payload)

    # Reject field named "date" (must use "on_date").
    with pytest.raises(ValidationError):
        StartSpec.model_validate({"kind": "fixed", "date": "2027-01-01"})

    # Large non-negative integer offsets are accepted without arbitrary short caps.
    large = EndSpec(kind="duration", anchor="licence_start", months=12000, days=36500)
    assert large.months == 12000 and large.days == 36500


def test_territory_codes_rejects_non_list_or_tuple_containers() -> None:
    with pytest.raises(ValidationError, match="list or tuple"):
        Territory.model_validate({"state": "stated", "mode": "include", "codes": {"IN"}})
