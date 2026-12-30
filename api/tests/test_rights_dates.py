import ast
from dataclasses import FrozenInstanceError
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from app import rights_engine
from app.rights_engine.dates import (
    AnchorDates,
    DateOverflowError,
    EmptyWindow,
    ReplacementSpec,
    ResolvedDate,
    ResolvedWindow,
    TerminationSpec,
    UnresolvedDate,
    UnresolvedWindow,
    add_months_clamped,
    apply_replacement,
    apply_termination,
    resolve_end,
    resolve_start,
    resolve_window,
)
from app.rights_engine.types import EndSpec, StartSpec

_ENGINE_DIR = Path(rights_engine.__file__).resolve().parent


def test_rights_engine_package_import_purity() -> None:
    allowed_imports: dict[str, set[str]] = {
        "__init__.py": set(),
        "territories.py": {"collections", "types", "typing"},
        "types.py": {"app", "datetime", "pydantic", "typing"},
        "dates.py": {"app", "calendar", "dataclasses", "datetime", "typing"},
        "matching.py": {"app", "dataclasses", "datetime", "hashlib", "json", "typing"},
        "evaluate.py": {"app", "dataclasses", "datetime", "typing"},
        "explain.py": {"app", "dataclasses", "typing"},
    }
    py_files = sorted(p.name for p in _ENGINE_DIR.glob("*.py"))
    assert py_files == sorted(allowed_imports)

    forbidden_attr_calls = {"now", "utcnow", "today", "fromtimestamp", "monotonic", "time"}
    for name in py_files:
        source = (_ENGINE_DIR / name).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=name)
        roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    roots.add(alias.name.split(".", 1)[0])
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0, f"Relative import disallowed in {name}"
                assert node.module is not None
                roots.add(node.module.split(".", 1)[0])
                if node.module.startswith("app."):
                    assert node.module.startswith("app.rights_engine."), (
                        f"Cross-module app import disallowed in {name}: {node.module}"
                    )
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in forbidden_attr_calls, (
                    f"Potential clock/time call {node.func.attr!r} in {name}"
                )
        assert roots <= allowed_imports[name], f"Unexpected imports in {name}: {roots}"


@pytest.mark.parametrize(
    ("base", "months", "expected_date", "expected_clamped"),
    [
        (date(2027, 1, 15), 0, date(2027, 1, 15), False),
        (date(2027, 1, 15), 12, date(2028, 1, 15), False),
        (date(2027, 1, 31), 1, date(2027, 2, 28), True),
        (date(2027, 2, 28), 1, date(2027, 3, 28), False),
        (date(2028, 1, 31), 1, date(2028, 2, 29), True),  # leap year
        (date(2028, 2, 29), 12, date(2029, 2, 28), True),  # leap -> non-leap
        (date(2028, 2, 29), 48, date(2032, 2, 29), False),  # leap -> leap
        (date(2027, 3, 31), 1, date(2027, 4, 30), True),
        (date(2027, 12, 31), 2, date(2028, 2, 29), True),  # year rollover + leap year
    ],
)
def test_add_months_clamped_and_leap_years(
    base: date,
    months: int,
    expected_date: date,
    expected_clamped: bool,
) -> None:
    assert add_months_clamped(base, months) == (expected_date, expected_clamped)


def test_add_months_clamped_rejects_bad_inputs_and_overflow() -> None:
    with pytest.raises(ValueError, match="non-negative"):
        add_months_clamped(date(2027, 1, 1), -1)
    with pytest.raises(ValueError, match="integer"):
        add_months_clamped(date(2027, 1, 1), True)
    with pytest.raises(ValueError, match="calendar date"):
        add_months_clamped(datetime(2027, 1, 1, 0, 0, tzinfo=UTC), 1)
    with pytest.raises(DateOverflowError):
        add_months_clamped(date(9999, 12, 15), 1)
    with pytest.raises(DateOverflowError):
        add_months_clamped(date(2027, 1, 1), 10**20)


def test_blueprint_duration_end_examples_and_combinations() -> None:
    anchors = AnchorDates(
        signature=date(2027, 1, 15),
        delivery=date(2027, 1, 31),
        first_publication=date(2027, 2, 28),
        campaign_end=date(2028, 1, 31),
    )

    # Blueprint Sec. 15 examples verbatim:
    assert resolve_end(
        EndSpec(kind="duration", anchor="signature", months=12), anchors
    ) == ResolvedDate(date(2028, 1, 14))
    assert resolve_end(
        EndSpec(kind="duration", anchor="delivery", months=1), anchors
    ) == ResolvedDate(date(2027, 2, 28))
    assert resolve_end(
        EndSpec(kind="duration", anchor="first_publication", months=1), anchors
    ) == ResolvedDate(date(2027, 3, 27))

    # Leap-year clamping and non-clamping duration ends:
    assert resolve_end(
        EndSpec(kind="duration", anchor="campaign_end", months=1), anchors
    ) == ResolvedDate(date(2028, 2, 29))
    leap_anchors = AnchorDates(signature=date(2028, 2, 29))
    assert resolve_end(
        EndSpec(kind="duration", anchor="signature", months=12), leap_anchors
    ) == ResolvedDate(date(2029, 2, 28))
    assert resolve_end(
        EndSpec(kind="duration", anchor="signature", months=48), leap_anchors
    ) == ResolvedDate(date(2032, 2, 28))

    # Zero-month duration: end = anchor + days - 1.
    assert resolve_end(
        EndSpec(kind="duration", anchor="signature", months=0, days=1), anchors
    ) == ResolvedDate(date(2027, 1, 15))
    assert resolve_end(
        EndSpec(kind="duration", anchor="signature", months=0, days=10), anchors
    ) == ResolvedDate(date(2027, 1, 24))

    # Months + days (both clamped and unclamped):
    assert resolve_end(
        EndSpec(kind="duration", anchor="delivery", months=1, days=2), anchors
    ) == ResolvedDate(date(2027, 3, 2))  # clamped 2027-02-28 + 2d
    assert resolve_end(
        EndSpec(kind="duration", anchor="signature", months=1, days=2), anchors
    ) == ResolvedDate(date(2027, 2, 16))  # unclamped 2027-02-15 - 1d + 2d


def test_resolve_start_and_end_all_kinds_and_missing_anchors() -> None:
    anchors = AnchorDates(signature=date(2027, 1, 31))

    # StartSpec: fixed, anchor (with clamping + days), missing anchor, unstated, unclear.
    assert resolve_start(StartSpec(kind="fixed", on_date=date(2027, 3, 1)), anchors) == (
        ResolvedDate(date(2027, 3, 1))
    )
    assert resolve_start(
        StartSpec(kind="anchor", anchor="signature", months=1, days=2), anchors
    ) == ResolvedDate(date(2027, 3, 2))
    assert resolve_start(
        StartSpec(kind="anchor", anchor="delivery", months=0, days=0), anchors
    ) == UnresolvedDate(reason="ANCHOR_DATE_MISSING", anchor="delivery")
    assert resolve_start(StartSpec(kind="unstated"), anchors) == UnresolvedDate(
        reason="UNCLEAR_TERM"
    )
    assert resolve_start(StartSpec(kind="unclear"), anchors) == UnresolvedDate(
        reason="UNCLEAR_TERM"
    )

    # EndSpec: fixed, perpetual (explicit None), missing anchor, licence_start missing,
    # unstated, unclear.
    assert resolve_end(EndSpec(kind="fixed", on_date=date(2027, 12, 31)), anchors) == ResolvedDate(
        date(2027, 12, 31)
    )
    assert resolve_end(EndSpec(kind="perpetual"), anchors) is None
    assert resolve_end(
        EndSpec(kind="duration", anchor="first_publication", months=6), anchors
    ) == UnresolvedDate(reason="ANCHOR_DATE_MISSING", anchor="first_publication")
    assert resolve_end(
        EndSpec(kind="duration", anchor="licence_start", months=6), anchors, licence_start=None
    ) == UnresolvedDate(reason="ANCHOR_DATE_MISSING", anchor="licence_start")
    assert resolve_end(EndSpec(kind="unstated"), anchors) == UnresolvedDate(reason="UNCLEAR_TERM")
    assert resolve_end(EndSpec(kind="unclear"), anchors) == UnresolvedDate(reason="UNCLEAR_TERM")


def test_resolve_window_variants_and_no_negative_intervals() -> None:
    anchors = AnchorDates(signature=date(2027, 1, 15))

    # Fixed + duration from licence_start.
    assert resolve_window(
        StartSpec(kind="fixed", on_date=date(2027, 1, 15)),
        EndSpec(kind="duration", anchor="licence_start", months=12),
        anchors,
    ) == ResolvedWindow(start=date(2027, 1, 15), end=date(2028, 1, 14))

    # DST transition calendar dates remain strictly calendar-day based (timezone-independent).
    dst_window = resolve_window(
        StartSpec(kind="fixed", on_date=date(2027, 3, 13)),
        EndSpec(kind="duration", anchor="licence_start", months=0, days=3),
        anchors,
    )
    assert dst_window == ResolvedWindow(start=date(2027, 3, 13), end=date(2027, 3, 15))
    dst_fall = resolve_window(
        StartSpec(kind="fixed", on_date=date(2027, 11, 6)),
        EndSpec(kind="duration", anchor="licence_start", months=0, days=3),
        anchors,
    )
    assert dst_fall == ResolvedWindow(start=date(2027, 11, 6), end=date(2027, 11, 8))

    # Fixed + perpetual.
    assert resolve_window(
        StartSpec(kind="fixed", on_date=date(2027, 1, 15)),
        EndSpec(kind="perpetual"),
        anchors,
    ) == ResolvedWindow(start=date(2027, 1, 15), end=None)

    # Single-day inclusive window.
    assert resolve_window(
        StartSpec(kind="fixed", on_date=date(2027, 1, 15)),
        EndSpec(kind="fixed", on_date=date(2027, 1, 15)),
        anchors,
    ) == ResolvedWindow(start=date(2027, 1, 15), end=date(2027, 1, 15))

    # Missing start anchor propagates to licence_start end.
    w_missing = resolve_window(
        StartSpec(kind="anchor", anchor="delivery"),
        EndSpec(kind="duration", anchor="licence_start", months=6),
        anchors,
    )
    assert w_missing == UnresolvedWindow(
        reason="ANCHOR_DATE_MISSING",
        start=UnresolvedDate(reason="ANCHOR_DATE_MISSING", anchor="delivery"),
        end=UnresolvedDate(reason="ANCHOR_DATE_MISSING", anchor="licence_start"),
    )

    # Unstated/unclear dates never become perpetual.
    w_unstated_end = resolve_window(
        StartSpec(kind="fixed", on_date=date(2027, 1, 15)),
        EndSpec(kind="unstated"),
        anchors,
    )
    assert isinstance(w_unstated_end, UnresolvedWindow)
    assert w_unstated_end.reason == "UNCLEAR_TERM"

    w_unstated_start = resolve_window(
        StartSpec(kind="unstated"),
        EndSpec(kind="perpetual"),
        anchors,
    )
    assert isinstance(w_unstated_start, UnresolvedWindow)
    assert w_unstated_start.reason == "UNCLEAR_TERM"

    # Inverted end < start never produces a negative ResolvedWindow.
    w_inverted = resolve_window(
        StartSpec(kind="fixed", on_date=date(2028, 1, 1)),
        EndSpec(kind="fixed", on_date=date(2027, 12, 31)),
        anchors,
    )
    assert w_inverted == UnresolvedWindow(
        reason="UNCLEAR_TERM",
        start=ResolvedDate(date(2028, 1, 1)),
        end=ResolvedDate(date(2027, 12, 31)),
    )


def test_python_calendar_boundary_and_overflow_errors() -> None:
    # Exact boundary dates succeed without spurious intermediate overflow.
    assert resolve_end(
        EndSpec(kind="duration", anchor="signature", months=0, days=1),
        AnchorDates(signature=date(9999, 12, 31)),
    ) == ResolvedDate(date(9999, 12, 31))
    assert resolve_end(
        EndSpec(kind="duration", anchor="signature", months=12, days=0),
        AnchorDates(signature=date(9998, 12, 31)),
    ) == ResolvedDate(date(9999, 12, 30))
    assert resolve_end(
        EndSpec(kind="duration", anchor="signature", months=1, days=0),
        AnchorDates(signature=date(1, 1, 1)),
    ) == ResolvedDate(date(1, 1, 31))

    # Overflows at Python max year and timedelta magnitude raise DateOverflowError.
    with pytest.raises(DateOverflowError):
        resolve_start(
            StartSpec(kind="anchor", anchor="signature", days=1),
            AnchorDates(signature=date(9999, 12, 31)),
        )
    with pytest.raises(DateOverflowError):
        resolve_end(
            EndSpec(kind="duration", anchor="signature", months=120000),
            AnchorDates(signature=date(2027, 1, 1)),
        )
    with pytest.raises(DateOverflowError):
        resolve_end(
            EndSpec(kind="duration", anchor="signature", months=0, days=10**20),
            AnchorDates(signature=date(2027, 1, 1)),
        )
    assert resolve_end(
        EndSpec(kind="duration", anchor="signature", months=1, days=2),
        AnchorDates(signature=date(9999, 11, 30)),
    ) == ResolvedDate(date(9999, 12, 31))
    with pytest.raises(DateOverflowError):
        resolve_end(
            EndSpec(kind="duration", anchor="signature", months=1, days=3),
            AnchorDates(signature=date(9999, 11, 30)),
        )


def test_apply_termination_for_grants_and_prohibitions() -> None:
    grant_window = ResolvedWindow(start=date(2027, 1, 1), end=date(2027, 12, 31))
    perpetual_window = ResolvedWindow(start=date(2027, 1, 1), end=None)
    unresolved_window = UnresolvedWindow(
        reason="ANCHOR_DATE_MISSING",
        start=ResolvedDate(date(2027, 1, 1)),
        end=UnresolvedDate(reason="ANCHOR_DATE_MISSING", anchor="campaign_end"),
    )

    not_terminated = TerminationSpec(state="not_terminated")
    unresolved_term = TerminationSpec(state="unresolved")

    assert apply_termination(grant_window, not_terminated, effect="grant") == grant_window

    # Before and on grant start -> EmptyWindow(reason="AGREEMENT_TERMINATED").
    before_start = TerminationSpec(state="confirmed", effective_on=date(2026, 12, 31))
    at_start = TerminationSpec(state="confirmed", effective_on=date(2027, 1, 1))
    assert apply_termination(grant_window, before_start, effect="grant") == EmptyWindow(
        reason="AGREEMENT_TERMINATED", effective_on=date(2026, 12, 31)
    )
    assert apply_termination(grant_window, at_start, effect="grant") == EmptyWindow(
        reason="AGREEMENT_TERMINATED", effective_on=date(2027, 1, 1)
    )
    assert apply_termination(unresolved_window, at_start, effect="grant") == EmptyWindow(
        reason="AGREEMENT_TERMINATED", effective_on=date(2027, 1, 1)
    )

    # Inside window -> last active day is effective_on - 1.
    mid = TerminationSpec(state="confirmed", effective_on=date(2027, 6, 15))
    assert apply_termination(grant_window, mid, effect="grant") == ResolvedWindow(
        start=date(2027, 1, 1), end=date(2027, 6, 14)
    )
    assert apply_termination(perpetual_window, mid, effect="grant") == ResolvedWindow(
        start=date(2027, 1, 1), end=date(2027, 6, 14)
    )

    # On final day removes that day; day after end leaves window intact.
    assert apply_termination(
        grant_window,
        TerminationSpec(state="confirmed", effective_on=date(2027, 12, 31)),
        effect="grant",
    ) == ResolvedWindow(start=date(2027, 1, 1), end=date(2027, 12, 30))
    assert (
        apply_termination(
            grant_window,
            TerminationSpec(state="confirmed", effective_on=date(2028, 1, 1)),
            effect="grant",
        )
        == grant_window
    )

    # Unresolved termination produces UnresolvedWindow (distinct from EmptyWindow/confirmed).
    assert apply_termination(grant_window, unresolved_term, effect="grant") == UnresolvedWindow(
        reason="UNCLEAR_TERM",
        start=ResolvedDate(date(2027, 1, 1)),
        end=ResolvedDate(date(2027, 12, 31)),
    )
    assert apply_termination(unresolved_window, unresolved_term, effect="grant") == (
        unresolved_window
    )
    # Empty window remains empty even if termination is unresolved.
    empty = EmptyWindow(reason="REPLACED", effective_on=date(2027, 1, 1))
    assert apply_termination(empty, unresolved_term, effect="grant") == empty

    # Prohibitions are NEVER truncated or removed by termination (confirmed or unresolved).
    assert apply_termination(grant_window, before_start, effect="prohibition") == grant_window
    assert apply_termination(grant_window, at_start, effect="prohibition") == grant_window
    assert apply_termination(grant_window, mid, effect="prohibition") == grant_window
    assert apply_termination(grant_window, unresolved_term, effect="prohibition") == grant_window
    assert apply_termination(perpetual_window, mid, effect="prohibition") == perpetual_window


def test_apply_replacement_for_grants_and_prohibitions() -> None:
    window = ResolvedWindow(start=date(2027, 1, 1), end=date(2027, 12, 31))
    perpetual = ResolvedWindow(start=date(2027, 1, 1), end=None)
    unresolved = UnresolvedWindow(
        reason="ANCHOR_DATE_MISSING",
        start=ResolvedDate(date(2027, 1, 1)),
        end=UnresolvedDate(reason="ANCHOR_DATE_MISSING", anchor="delivery"),
    )

    # Replacement applies symmetrically to grants and prohibitions (no effect parameter).
    before = ReplacementSpec(effective_from=ResolvedDate(date(2026, 12, 1)))
    at_start = ReplacementSpec(effective_from=ResolvedDate(date(2027, 1, 1)))
    mid = ReplacementSpec(effective_from=ResolvedDate(date(2027, 5, 10)))
    after = ReplacementSpec(effective_from=ResolvedDate(date(2028, 1, 1)))
    unresolved_repl = ReplacementSpec(
        effective_from=UnresolvedDate(reason="ANCHOR_DATE_MISSING", anchor="delivery")
    )

    assert apply_replacement(window, before) == EmptyWindow(
        reason="REPLACED", effective_on=date(2026, 12, 1)
    )
    assert apply_replacement(window, at_start) == EmptyWindow(
        reason="REPLACED", effective_on=date(2027, 1, 1)
    )
    assert apply_replacement(unresolved, at_start) == EmptyWindow(
        reason="REPLACED", effective_on=date(2027, 1, 1)
    )
    assert apply_replacement(window, mid) == ResolvedWindow(
        start=date(2027, 1, 1), end=date(2027, 5, 9)
    )
    assert apply_replacement(perpetual, mid) == ResolvedWindow(
        start=date(2027, 1, 1), end=date(2027, 5, 9)
    )
    assert apply_replacement(window, after) == window

    # Unresolved replacement preserves uncertainty.
    assert apply_replacement(window, unresolved_repl) == UnresolvedWindow(
        reason="UNCLEAR_TERM",
        start=ResolvedDate(date(2027, 1, 1)),
        end=ResolvedDate(date(2027, 12, 31)),
    )
    assert apply_replacement(unresolved, unresolved_repl) == unresolved

    # Already-empty window stays empty.
    empty = EmptyWindow(reason="AGREEMENT_TERMINATED", effective_on=date(2027, 2, 1))
    assert apply_replacement(empty, unresolved_repl) == empty
    assert apply_replacement(empty, mid) == empty


def test_dataclass_invariants_immutability_and_determinism() -> None:
    dt = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)

    with pytest.raises(ValueError, match="calendar date"):
        AnchorDates(signature=dt)
    with pytest.raises(ValueError, match="effective_on is required"):
        TerminationSpec(state="confirmed")
    with pytest.raises(ValueError, match="must be None"):
        TerminationSpec(state="not_terminated", effective_on=date(2027, 1, 1))
    with pytest.raises(ValueError, match="must be None"):
        TerminationSpec(state="unresolved", effective_on=date(2027, 1, 1))
    with pytest.raises(ValueError, match="calendar date"):
        TerminationSpec(state="confirmed", effective_on=dt)
    with pytest.raises(ValueError, match="must not precede"):
        ResolvedWindow(start=date(2027, 6, 1), end=date(2027, 5, 31))
    with pytest.raises(ValueError, match="calendar date"):
        EmptyWindow(reason="REPLACED", effective_on=dt)
    with pytest.raises(ValueError, match="anchor may only be set"):
        UnresolvedDate(reason="UNCLEAR_TERM", anchor="signature")

    # All dataclasses are frozen and slotted.
    instances: list[Any] = [
        AnchorDates(signature=date(2027, 1, 1)),
        TerminationSpec(state="not_terminated"),
        ReplacementSpec(effective_from=ResolvedDate(date(2027, 1, 1))),
        ResolvedDate(date(2027, 1, 1)),
        UnresolvedDate(reason="UNCLEAR_TERM"),
        ResolvedWindow(start=date(2027, 1, 1), end=date(2027, 1, 2)),
        EmptyWindow(reason="REPLACED", effective_on=date(2027, 1, 1)),
        UnresolvedWindow(reason="UNCLEAR_TERM"),
    ]
    for obj in instances:
        assert not hasattr(obj, "__dict__")
        first_field = obj.__slots__[0]
        with pytest.raises(FrozenInstanceError):
            setattr(obj, first_field, None)

    # Determinism across repeated calls.
    anchors = AnchorDates(signature=date(2027, 1, 31))
    start = StartSpec(kind="anchor", anchor="signature", months=1)
    end = EndSpec(kind="duration", anchor="licence_start", months=12)
    results = [resolve_window(start, end, anchors) for _ in range(5)]
    assert len(set(results)) == 1


def test_dates_defensive_validation_branches() -> None:
    from app.rights_engine import dates as dates_mod

    anchors = AnchorDates(signature=date(2027, 1, 1))
    win = ResolvedWindow(start=date(2027, 1, 1), end=date(2027, 1, 31))

    with pytest.raises(ValueError, match="days must be an integer"):
        dates_mod._add_days_checked(date(2027, 1, 1), True)
    with pytest.raises(ValueError, match="Unknown anchor"):
        anchors.get("bogus")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Invalid termination state"):
        TerminationSpec(state="bogus")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Invalid unresolved date reason"):
        UnresolvedDate(reason="BOGUS")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Invalid anchor"):
        UnresolvedDate(reason="ANCHOR_DATE_MISSING", anchor="bogus")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="ResolvedDate or UnresolvedDate"):
        ReplacementSpec(effective_from="bad")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Invalid empty window reason"):
        EmptyWindow(reason="BOGUS", effective_on=date(2027, 1, 1))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Invalid unresolved window reason"):
        UnresolvedWindow(reason="BOGUS")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="start must be"):
        UnresolvedWindow(reason="UNCLEAR_TERM", start="bad")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="end must be"):
        UnresolvedWindow(reason="UNCLEAR_TERM", end="bad")  # type: ignore[arg-type]

    # model_construct bypasses Pydantic checks; dates.py rejects invalid states directly.
    with pytest.raises(ValueError, match="requires on_date"):
        resolve_start(StartSpec.model_construct(kind="fixed", on_date=None), anchors)
    with pytest.raises(ValueError, match="requires anchor"):
        resolve_start(StartSpec.model_construct(kind="anchor", anchor=None), anchors)
    with pytest.raises(ValueError, match="Unsupported StartSpec.kind"):
        resolve_start(StartSpec.model_construct(kind="bogus"), anchors)
    with pytest.raises(ValueError, match="requires on_date"):
        resolve_end(EndSpec.model_construct(kind="fixed", on_date=None), anchors)
    with pytest.raises(ValueError, match="requires anchor"):
        resolve_end(EndSpec.model_construct(kind="duration", anchor=None), anchors)
    with pytest.raises(ValueError, match="duration must be positive"):
        resolve_end(
            EndSpec.model_construct(kind="duration", anchor="signature", months=0, days=0),
            anchors,
        )
    with pytest.raises(ValueError, match="Unsupported EndSpec.kind"):
        resolve_end(EndSpec.model_construct(kind="bogus"), anchors)

    with pytest.raises(ValueError, match="TerminationSpec"):
        apply_termination(win, "bad", effect="grant")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Invalid usage effect"):
        apply_termination(win, TerminationSpec(state="not_terminated"), effect="bogus")  # type: ignore[arg-type]
    bypassed_term = TerminationSpec(state="not_terminated")
    object.__setattr__(bypassed_term, "state", "confirmed")
    with pytest.raises(ValueError, match="effective_on is required"):
        apply_termination(win, bypassed_term, effect="grant")
    with pytest.raises(ValueError, match="ReplacementSpec"):
        apply_replacement(win, "bad")  # type: ignore[arg-type]

    # UnresolvedWindow with UnresolvedDate start stays unresolved under
    # confirmed termination or replacement.
    unres_start = UnresolvedWindow(
        reason="ANCHOR_DATE_MISSING",
        start=UnresolvedDate(reason="ANCHOR_DATE_MISSING", anchor="delivery"),
    )
    assert (
        apply_termination(
            unres_start,
            TerminationSpec(state="confirmed", effective_on=date(2027, 1, 1)),
            effect="grant",
        )
        == unres_start
    )
    assert (
        apply_replacement(
            unres_start,
            ReplacementSpec(effective_from=ResolvedDate(date(2027, 1, 1))),
        )
        == unres_start
    )
