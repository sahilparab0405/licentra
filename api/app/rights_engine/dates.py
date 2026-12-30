"""Pure calendar-date arithmetic and term-window resolution (Blueprint Sec. 15).

This module operates strictly on timezone-independent calendar ``date`` values
(the caller supplies dates already interpreted in the agreement's timezone).
It imports only Python standard-library modules and ``app.rights_engine.types``
and contains no database, network, clock, filesystem, or LLM code.

No T10 matching, atomisation, or permission decisions live here.
"""

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal

from app.rights_engine.types import Anchor, EndAnchor, EndSpec, StartSpec, UsageEffect

TerminationState = Literal["not_terminated", "confirmed", "unresolved"]
DateUnresolvedReason = Literal["ANCHOR_DATE_MISSING", "UNCLEAR_TERM"]
EmptyWindowReason = Literal["AGREEMENT_TERMINATED", "REPLACED"]
WindowUnresolvedReason = Literal["ANCHOR_DATE_MISSING", "UNCLEAR_TERM"]

_VALID_TERMINATION_STATES = ("not_terminated", "confirmed", "unresolved")
_VALID_DATE_UNRESOLVED_REASONS = ("ANCHOR_DATE_MISSING", "UNCLEAR_TERM")
_VALID_EMPTY_WINDOW_REASONS = ("AGREEMENT_TERMINATED", "REPLACED")
_VALID_END_ANCHORS = (
    "signature",
    "delivery",
    "first_publication",
    "campaign_end",
    "licence_start",
)


class DateOverflowError(ValueError):
    """Raised when calendar-date arithmetic exceeds Python's supported range."""


def _require_calendar_date(value: object, *, field_name: str) -> date:
    if isinstance(value, datetime) or not isinstance(value, date):
        raise ValueError(f"{field_name} must be a calendar date (not {type(value).__name__}).")
    return value


def _require_optional_calendar_date(value: object, *, field_name: str) -> date | None:
    if value is None:
        return None
    return _require_calendar_date(value, field_name=field_name)


def _require_non_neg_int(value: object, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer, not {type(value).__name__}.")
    if value < 0:
        raise ValueError(f"{field_name} must be non-negative.")
    return value


def _add_days_checked(base: date, days: int) -> date:
    if isinstance(days, bool) or not isinstance(days, int):
        raise ValueError(f"days must be an integer, not {type(days).__name__}.")
    try:
        return base + timedelta(days=days)
    except OverflowError as exc:
        raise DateOverflowError(
            f"Adding {days} day(s) to {base.isoformat()} overflows supported calendar bounds."
        ) from exc


@dataclass(frozen=True, slots=True)
class AnchorDates:
    """Known agreement/asset calendar anchor dates (missing anchors stay ``None``)."""

    signature: date | None = None
    delivery: date | None = None
    first_publication: date | None = None
    campaign_end: date | None = None

    def __post_init__(self) -> None:
        _require_optional_calendar_date(self.signature, field_name="signature")
        _require_optional_calendar_date(self.delivery, field_name="delivery")
        _require_optional_calendar_date(self.first_publication, field_name="first_publication")
        _require_optional_calendar_date(self.campaign_end, field_name="campaign_end")

    def get(self, anchor: Anchor) -> date | None:
        if anchor == "signature":
            return self.signature
        if anchor == "delivery":
            return self.delivery
        if anchor == "first_publication":
            return self.first_publication
        if anchor == "campaign_end":
            return self.campaign_end
        raise ValueError(f"Unknown anchor: {anchor!r}.")


@dataclass(frozen=True, slots=True)
class TerminationSpec:
    """Explicit agreement termination state (only ``confirmed`` carries ``effective_on``)."""

    state: TerminationState
    effective_on: date | None = None

    def __post_init__(self) -> None:
        if self.state not in _VALID_TERMINATION_STATES:
            raise ValueError(f"Invalid termination state: {self.state!r}.")
        if self.state == "confirmed":
            if self.effective_on is None:
                raise ValueError("effective_on is required when termination state is 'confirmed'.")
            _require_calendar_date(self.effective_on, field_name="effective_on")
        elif self.effective_on is not None:
            raise ValueError("effective_on must be None unless termination state is 'confirmed'.")


@dataclass(frozen=True, slots=True)
class ResolvedDate:
    """A resolved calendar date."""

    value: date

    def __post_init__(self) -> None:
        _require_calendar_date(self.value, field_name="value")


@dataclass(frozen=True, slots=True)
class UnresolvedDate:
    """An explicitly unresolved date (never treated as perpetual)."""

    reason: DateUnresolvedReason
    anchor: EndAnchor | None = None

    def __post_init__(self) -> None:
        if self.reason not in _VALID_DATE_UNRESOLVED_REASONS:
            raise ValueError(f"Invalid unresolved date reason: {self.reason!r}.")
        if self.anchor is not None:
            if self.anchor not in _VALID_END_ANCHORS:
                raise ValueError(f"Invalid anchor: {self.anchor!r}.")
            if self.reason != "ANCHOR_DATE_MISSING":
                raise ValueError("anchor may only be set when reason is 'ANCHOR_DATE_MISSING'.")


@dataclass(frozen=True, slots=True)
class ReplacementSpec:
    """Effective boundary for a ``replaces`` relation targeting an older term."""

    effective_from: ResolvedDate | UnresolvedDate

    def __post_init__(self) -> None:
        if not isinstance(self.effective_from, (ResolvedDate, UnresolvedDate)):
            raise ValueError("effective_from must be a ResolvedDate or UnresolvedDate.")


@dataclass(frozen=True, slots=True)
class ResolvedWindow:
    """An inclusive calendar-date window (``end=None`` means explicitly perpetual)."""

    start: date
    end: date | None

    def __post_init__(self) -> None:
        _require_calendar_date(self.start, field_name="start")
        _require_optional_calendar_date(self.end, field_name="end")
        if self.end is not None and self.end < self.start:
            raise ValueError("ResolvedWindow.end must not precede ResolvedWindow.start.")


@dataclass(frozen=True, slots=True)
class EmptyWindow:
    """Explicit empty window when termination or replacement leaves no remaining days."""

    reason: EmptyWindowReason
    effective_on: date

    def __post_init__(self) -> None:
        if self.reason not in _VALID_EMPTY_WINDOW_REASONS:
            raise ValueError(f"Invalid empty window reason: {self.reason!r}.")
        _require_calendar_date(self.effective_on, field_name="effective_on")


@dataclass(frozen=True, slots=True)
class UnresolvedWindow:
    """Explicitly unresolved window; never treated as active, perpetual, or empty."""

    reason: WindowUnresolvedReason
    start: ResolvedDate | UnresolvedDate | None = None
    end: ResolvedDate | UnresolvedDate | None = None

    def __post_init__(self) -> None:
        if self.reason not in _VALID_DATE_UNRESOLVED_REASONS:
            raise ValueError(f"Invalid unresolved window reason: {self.reason!r}.")
        if self.start is not None and not isinstance(self.start, (ResolvedDate, UnresolvedDate)):
            raise ValueError("start must be ResolvedDate, UnresolvedDate, or None.")
        if self.end is not None and not isinstance(self.end, (ResolvedDate, UnresolvedDate)):
            raise ValueError("end must be ResolvedDate, UnresolvedDate, or None.")


TermWindow = ResolvedWindow | EmptyWindow | UnresolvedWindow


def add_months_clamped(base: date, months: int) -> tuple[date, bool]:
    """Add ``months`` calendar months to ``base``, clamping to the target month end.

    Returns ``(result_date, clamped)`` where ``clamped`` is ``True`` iff
    ``base.day`` exceeded the last day of the target month.
    """
    _require_calendar_date(base, field_name="base")
    _require_non_neg_int(months, field_name="months")

    total_months = (base.month - 1) + months
    target_year = base.year + total_months // 12
    target_month = (total_months % 12) + 1

    if target_year < date.min.year or target_year > date.max.year:
        raise DateOverflowError(
            f"Adding {months} month(s) to {base.isoformat()} overflows supported calendar bounds."
        )

    last_day = calendar.monthrange(target_year, target_month)[1]
    if base.day > last_day:
        return date(target_year, target_month, last_day), True
    return date(target_year, target_month, base.day), False


def resolve_start(spec: StartSpec, anchors: AnchorDates) -> ResolvedDate | UnresolvedDate:
    """Resolve a ``StartSpec`` to a calendar date or explicit ``UnresolvedDate``."""
    if spec.kind == "fixed":
        if spec.on_date is None:
            raise ValueError("StartSpec with kind='fixed' requires on_date.")
        return ResolvedDate(_require_calendar_date(spec.on_date, field_name="on_date"))

    if spec.kind == "anchor":
        if spec.anchor is None:
            raise ValueError("StartSpec with kind='anchor' requires anchor.")
        base = anchors.get(spec.anchor)
        if base is None:
            return UnresolvedDate(reason="ANCHOR_DATE_MISSING", anchor=spec.anchor)
        months = _require_non_neg_int(spec.months, field_name="months")
        days = _require_non_neg_int(spec.days, field_name="days")
        shifted, _ = add_months_clamped(base, months)
        return ResolvedDate(_add_days_checked(shifted, days))

    if spec.kind in ("unstated", "unclear"):
        return UnresolvedDate(reason="UNCLEAR_TERM")

    raise ValueError(f"Unsupported StartSpec.kind: {spec.kind!r}.")


def resolve_end(
    spec: EndSpec,
    anchors: AnchorDates,
    *,
    licence_start: date | None = None,
) -> ResolvedDate | UnresolvedDate | None:
    """Resolve an ``EndSpec`` to a date, ``None`` (perpetual), or ``UnresolvedDate``.

    Duration-end rule (Blueprint Sec. 15):
    - If ``months == 0``: ``end = anchor + days - 1``.
    - If ``months > 0``: ``t, clamped = add_months_clamped(anchor, months)``.
      If ``clamped``, ``base_end = t``; otherwise ``base_end = t - 1 day``.
      Then add ``days``.
    """
    _require_optional_calendar_date(licence_start, field_name="licence_start")

    if spec.kind == "fixed":
        if spec.on_date is None:
            raise ValueError("EndSpec with kind='fixed' requires on_date.")
        return ResolvedDate(_require_calendar_date(spec.on_date, field_name="on_date"))

    if spec.kind == "perpetual":
        return None

    if spec.kind == "duration":
        if spec.anchor is None:
            raise ValueError("EndSpec with kind='duration' requires anchor.")
        base = licence_start if spec.anchor == "licence_start" else anchors.get(spec.anchor)
        if base is None:
            return UnresolvedDate(reason="ANCHOR_DATE_MISSING", anchor=spec.anchor)
        months = _require_non_neg_int(spec.months, field_name="months")
        days = _require_non_neg_int(spec.days, field_name="days")
        if months == 0 and days == 0:
            raise ValueError("EndSpec duration must be positive (months > 0 or days > 0).")
        if months == 0:
            return ResolvedDate(_add_days_checked(base, days - 1))
        target, clamped = add_months_clamped(base, months)
        effective_days = days if clamped else days - 1
        return ResolvedDate(_add_days_checked(target, effective_days))

    if spec.kind in ("unstated", "unclear"):
        return UnresolvedDate(reason="UNCLEAR_TERM")

    raise ValueError(f"Unsupported EndSpec.kind: {spec.kind!r}.")


def resolve_window(
    start_spec: StartSpec,
    end_spec: EndSpec,
    anchors: AnchorDates,
) -> TermWindow:
    """Resolve paired start and end specs into an inclusive ``TermWindow``."""
    resolved_start = resolve_start(start_spec, anchors)
    licence_start = resolved_start.value if isinstance(resolved_start, ResolvedDate) else None
    resolved_end = resolve_end(end_spec, anchors, licence_start=licence_start)

    if isinstance(resolved_start, UnresolvedDate):
        return UnresolvedWindow(
            reason=resolved_start.reason,
            start=resolved_start,
            end=resolved_end,
        )

    if isinstance(resolved_end, UnresolvedDate):
        return UnresolvedWindow(
            reason=resolved_end.reason,
            start=resolved_start,
            end=resolved_end,
        )

    end_date = resolved_end.value if isinstance(resolved_end, ResolvedDate) else None
    if end_date is not None and end_date < resolved_start.value:
        return UnresolvedWindow(
            reason="UNCLEAR_TERM",
            start=resolved_start,
            end=resolved_end,
        )

    return ResolvedWindow(start=resolved_start.value, end=end_date)


def apply_termination(
    window: TermWindow,
    termination: TerminationSpec,
    *,
    effect: UsageEffect,
) -> TermWindow:
    """Apply agreement termination semantics to a ``TermWindow``.

    Confirmed termination truncates grants only (``effective_on`` is the first
    day without rights). Prohibitions are never removed or truncated by
    termination. Unresolved termination leaves uncertainty explicit without
    pretending the grant is terminated or unaffected.
    """
    if not isinstance(termination, TerminationSpec):
        raise ValueError("termination must be a TerminationSpec.")
    if effect not in ("grant", "prohibition"):
        raise ValueError(f"Invalid usage effect: {effect!r}.")

    if effect == "prohibition" or termination.state == "not_terminated":
        return window

    if isinstance(window, EmptyWindow):
        return window

    if termination.state == "unresolved":
        if isinstance(window, UnresolvedWindow):
            return window
        return UnresolvedWindow(
            reason="UNCLEAR_TERM",
            start=ResolvedDate(window.start),
            end=None if window.end is None else ResolvedDate(window.end),
        )

    effective_on = termination.effective_on
    if effective_on is None:
        raise ValueError("effective_on is required when termination state is 'confirmed'.")

    if isinstance(window, UnresolvedWindow):
        if isinstance(window.start, ResolvedDate) and effective_on <= window.start.value:
            return EmptyWindow(reason="AGREEMENT_TERMINATED", effective_on=effective_on)
        return window

    if effective_on <= window.start:
        return EmptyWindow(reason="AGREEMENT_TERMINATED", effective_on=effective_on)

    last_active_day = _add_days_checked(effective_on, -1)
    if window.end is None or last_active_day < window.end:
        return ResolvedWindow(start=window.start, end=last_active_day)
    return window


def apply_replacement(window: TermWindow, replacement: ReplacementSpec) -> TermWindow:
    """Truncate an older term window (grant or prohibition) from ``effective_from``."""
    if not isinstance(replacement, ReplacementSpec):
        raise ValueError("replacement must be a ReplacementSpec.")

    if isinstance(window, EmptyWindow):
        return window

    effective = replacement.effective_from
    if isinstance(effective, UnresolvedDate):
        if isinstance(window, UnresolvedWindow):
            return window
        return UnresolvedWindow(
            reason="UNCLEAR_TERM",
            start=ResolvedDate(window.start),
            end=None if window.end is None else ResolvedDate(window.end),
        )

    effective_from = effective.value
    if isinstance(window, UnresolvedWindow):
        if isinstance(window.start, ResolvedDate) and effective_from <= window.start.value:
            return EmptyWindow(reason="REPLACED", effective_on=effective_from)
        return window

    if effective_from <= window.start:
        return EmptyWindow(reason="REPLACED", effective_on=effective_from)

    last_active_day = _add_days_checked(effective_from, -1)
    if window.end is None or last_active_day < window.end:
        return ResolvedWindow(start=window.start, end=last_active_day)
    return window
