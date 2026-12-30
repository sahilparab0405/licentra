"""Pure, immutable Pydantic v2 schemas for Licentra rights terms (Blueprint Sec. 13).

This module imports only Python standard-library modules, Pydantic v2, and
``app.rights_engine.territories``. It contains no database, network, clock,
filesystem, or LLM code, and performs no date arithmetic (see ``dates.py``).
"""

from datetime import date
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    TypeAdapter,
    field_validator,
    model_validator,
)

from app.rights_engine.territories import TerritoryMode, normalize_territory_codes

_STRICT_FROZEN = ConfigDict(extra="forbid", frozen=True)

DimState = Literal["stated", "unstated", "unclear"]
UsageType = Literal["organic", "paid", "whitelisted"]
Channel = Literal["instagram", "facebook", "tiktok", "youtube", "website", "other"]
ChannelValue = Channel | Literal["all"]
EditType = Literal["crop", "caption", "cutdown", "audio", "ai_modify"]
Anchor = Literal["signature", "delivery", "first_publication", "campaign_end"]
EndAnchor = Literal["signature", "delivery", "first_publication", "campaign_end", "licence_start"]
PreconditionKind = Literal["payment", "approval", "delivery", "other"]

UsageEffect = Literal["grant", "prohibition"]
EditingEffect = Literal["allow", "prohibit"]
RestrictedParty = Literal["creator", "brand", "unclear"]
OwnershipKind = Literal["creator_retains", "assigned_to_brand", "joint", "unclear"]

StartKind = Literal["fixed", "anchor", "unstated", "unclear"]
EndKind = Literal["fixed", "duration", "perpetual", "unstated", "unclear"]

NonNegInt = Annotated[StrictInt, Field(ge=0)]


def _normalize_optional_note(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _strip_required_text(value: str, *, field_name: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} must not be blank.")
    return stripped


def _validate_list_dim[ItemT](
    state: DimState,
    values: tuple[ItemT, ...],
    *,
    field_name: str,
) -> None:
    if state == "stated":
        if not values:
            raise ValueError(
                f"{field_name} must contain at least one value when state is 'stated'."
            )
    elif values:
        raise ValueError(f"{field_name} must be empty when state is not 'stated'.")

    seen: set[ItemT] = set()
    for item in values:
        if item in seen:
            raise ValueError(f"Duplicate value in {field_name}: {item!r}.")
        seen.add(item)


class Dim(BaseModel):
    """Base for every three-state contract dimension (stated, unstated, unclear)."""

    model_config = _STRICT_FROZEN

    state: DimState
    note: str | None = None

    @field_validator("note")
    @classmethod
    def normalize_note(cls, value: str | None) -> str | None:
        return _normalize_optional_note(value)


class Text(Dim):
    """Three-state free-text dimension; value allowed only when ``state == 'stated'``."""

    value: str | None = None

    @model_validator(mode="after")
    def validate_text_state(self) -> "Text":
        if self.state == "stated":
            if self.value is None:
                raise ValueError("value is required when state is 'stated'.")
            stripped = _strip_required_text(self.value, field_name="value")
            if stripped != self.value:
                object.__setattr__(self, "value", stripped)
        elif self.value is not None:
            # Reject even empty/whitespace strings on non-stated dimensions.
            raise ValueError("value must be omitted when state is not 'stated'.")
        return self


class UsageTypes(Dim):
    """Three-state list of usage types preserving input order without duplicates."""

    values: tuple[UsageType, ...] = ()

    @model_validator(mode="after")
    def validate_values(self) -> "UsageTypes":
        _validate_list_dim(self.state, self.values, field_name="values")
        return self


class Channels(Dim):
    """Three-state list of approved channels (no channel groups in T09)."""

    values: tuple[ChannelValue, ...] = ()

    @model_validator(mode="after")
    def validate_values(self) -> "Channels":
        _validate_list_dim(self.state, self.values, field_name="values")
        return self


class EditTypes(Dim):
    """Three-state list of editing permissions/prohibitions."""

    values: tuple[EditType, ...] = ()

    @model_validator(mode="after")
    def validate_values(self) -> "EditTypes":
        _validate_list_dim(self.state, self.values, field_name="values")
        return self


class Territory(Dim):
    """Three-state territory dimension validated through T09-A ``territories``."""

    mode: TerritoryMode | None = None
    codes: tuple[str, ...] = ()

    @field_validator("codes", mode="before")
    @classmethod
    def validate_codes(cls, value: object) -> tuple[str, ...]:
        if isinstance(value, (str, bytes, bytearray)):
            raise ValueError("codes must be a sequence of strings, not a bare string.")
        if not isinstance(value, (list, tuple)):
            raise ValueError("codes must be a list or tuple of territory code strings.")
        return normalize_territory_codes(value)

    @model_validator(mode="after")
    def validate_territory_state(self) -> "Territory":
        if self.state == "stated":
            if self.mode is None:
                raise ValueError("mode is required when state is 'stated'.")
            if self.mode == "include" and not self.codes:
                raise ValueError(
                    "include territory mode requires at least one recognized "
                    "country or region code."
                )
        else:
            if self.mode is not None or self.codes:
                raise ValueError("mode and codes must be omitted when state is not 'stated'.")
        return self


class Precondition(BaseModel):
    """Contractual precondition metadata that blocks permission until met."""

    model_config = _STRICT_FROZEN

    kind: PreconditionKind
    description: str

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str) -> str:
        return _strip_required_text(value, field_name="description")


class Scope(BaseModel):
    """Usage-type and channel scope shared across usage, editing, and approval terms."""

    model_config = _STRICT_FROZEN

    usage_types: UsageTypes
    channels: Channels


class StartSpec(BaseModel):
    """Structured term start specification (no date arithmetic in T09-B)."""

    model_config = _STRICT_FROZEN

    kind: StartKind
    on_date: date | None = None
    anchor: Anchor | None = None
    months: NonNegInt = 0
    days: NonNegInt = 0

    @model_validator(mode="after")
    def validate_start_spec(self) -> "StartSpec":
        if self.kind == "fixed":
            if self.on_date is None:
                raise ValueError("on_date is required when StartSpec.kind is 'fixed'.")
            if self.anchor is not None or self.months != 0 or self.days != 0:
                raise ValueError(
                    "anchor, months, and days must not be set when StartSpec.kind is 'fixed'."
                )
        elif self.kind == "anchor":
            if self.anchor is None:
                raise ValueError("anchor is required when StartSpec.kind is 'anchor'.")
            if self.on_date is not None:
                raise ValueError("on_date must not be set when StartSpec.kind is 'anchor'.")
        else:
            if (
                self.on_date is not None
                or self.anchor is not None
                or self.months != 0
                or self.days != 0
            ):
                raise ValueError(
                    "on_date, anchor, months, and days must not be set when "
                    f"StartSpec.kind is {self.kind!r}."
                )
        return self


class EndSpec(BaseModel):
    """Structured term end specification (no date arithmetic in T09-B)."""

    model_config = _STRICT_FROZEN

    kind: EndKind
    on_date: date | None = None
    anchor: EndAnchor | None = None
    months: NonNegInt = 0
    days: NonNegInt = 0

    @model_validator(mode="after")
    def validate_end_spec(self) -> "EndSpec":
        if self.kind == "fixed":
            if self.on_date is None:
                raise ValueError("on_date is required when EndSpec.kind is 'fixed'.")
            if self.anchor is not None or self.months != 0 or self.days != 0:
                raise ValueError(
                    "anchor, months, and days must not be set when EndSpec.kind is 'fixed'."
                )
        elif self.kind == "duration":
            if self.anchor is None:
                raise ValueError("anchor is required when EndSpec.kind is 'duration'.")
            if self.on_date is not None:
                raise ValueError("on_date must not be set when EndSpec.kind is 'duration'.")
            if self.months == 0 and self.days == 0:
                raise ValueError("duration must be positive (months > 0 or days > 0).")
        else:
            if (
                self.on_date is not None
                or self.anchor is not None
                or self.months != 0
                or self.days != 0
            ):
                raise ValueError(
                    "on_date, anchor, months, and days must not be set when "
                    f"EndSpec.kind is {self.kind!r}."
                )
        return self


class UsageTerm(BaseModel):
    model_config = _STRICT_FROZEN

    category: Literal["usage"]
    effect: UsageEffect
    scope: Scope
    territory: Territory
    start: StartSpec
    end: EndSpec
    preconditions: tuple[Precondition, ...] = ()
    obligations: tuple[str, ...] = ()

    @field_validator("obligations")
    @classmethod
    def validate_obligations(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(_strip_required_text(item, field_name="obligations") for item in value)


class EditingTerm(BaseModel):
    model_config = _STRICT_FROZEN

    category: Literal["editing"]
    effect: EditingEffect
    edits: EditTypes
    scope: Scope


class ApprovalTerm(BaseModel):
    model_config = _STRICT_FROZEN

    category: Literal["approval"]
    scope: Scope
    approver: Text
    method: Text


class ExclusivityTerm(BaseModel):
    model_config = _STRICT_FROZEN

    category: Literal["exclusivity"]
    restricted_party: RestrictedParty
    competitor_categories: Text
    territory: Territory
    start: StartSpec
    end: EndSpec


class OwnershipTerm(BaseModel):
    model_config = _STRICT_FROZEN

    category: Literal["ownership"]
    kind: OwnershipKind
    details: Text


class ExtensionOptionTerm(BaseModel):
    model_config = _STRICT_FROZEN

    category: Literal["extension_option"]
    holder: Text
    extension: Text
    notice: Text
    fee: Text


class TerminationTerm(BaseModel):
    model_config = _STRICT_FROZEN

    category: Literal["termination"]
    triggers: Text
    notice: Text
    post_termination: Text


Term = Annotated[
    UsageTerm
    | EditingTerm
    | ApprovalTerm
    | ExclusivityTerm
    | OwnershipTerm
    | ExtensionOptionTerm
    | TerminationTerm,
    Field(discriminator="category"),
]

TERM_ADAPTER: TypeAdapter[Term] = TypeAdapter(Term)
