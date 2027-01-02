"""Canonical GRID event, source-reference, and series-state patch models."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictModel(BaseModel):
    """Base for validated immutable domain records."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class EntityRef(StrictModel):
    """A source entity reference whose identity is scoped by its type."""

    entity_type: str
    source_id: str | None = None

    @field_validator("entity_type")
    @classmethod
    def nonempty_type(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("entity_type must not be blank")
        return value


class SourceRef(StrictModel):
    """Minimal trace to a source event without retaining the raw payload."""

    event_id: str
    envelope_id: str | None = None
    series_id: str
    session_key: str | None = None
    session_ordinal: int | None = None
    sequence_number: int | None = None
    event_index: int | None = None
    occurred_at: datetime
    source_kind: str = "grid"

    @field_validator("occurred_at")
    @classmethod
    def require_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must be timezone-aware")
        return value.astimezone(timezone.utc)

    @field_validator("event_id", "series_id")
    @classmethod
    def nonblank_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("event identity must not be blank")
        return value

    @field_validator("sequence_number", "event_index")
    @classmethod
    def nonnegative_order(cls, value: int | None) -> int | None:
        if value is not None and value < 0:
            raise ValueError("ordering values must be non-negative")
        return value

class PlayerStatePatch(StrictModel):
    """Documented player fields used by reconstruction, preserving omission."""

    player_id: str
    name: str | None = None
    character: str | None = None
    kills: int | None = None
    deaths: int | None = None
    alive: bool | None = None
    current_health: float | None = None
    position: dict[str, Any] | None = None


class TeamStatePatch(StrictModel):
    """Documented team fields and optionally represented players."""

    team_id: str
    name: str | None = None
    side: str | None = None
    score: int | None = None
    won: bool | None = None
    kills: int | None = None
    money: int | None = None
    players: list[PlayerStatePatch] | None = None


class GameStatePatch(StrictModel):
    """Documented game fields and optionally represented teams."""

    game_id: str
    map_name: str | None = None
    map_bounds: dict[str, Any] | None = None
    clock: dict[str, Any] | None = None
    teams: list[TeamStatePatch] | None = None


class SeriesStatePatch(StrictModel):
    """Normalized subset of seriesState; `model_fields_set` preserves presence."""

    series_id: str | None = None
    started: bool | None = None
    finished: bool | None = None
    valid: bool | None = None
    format: dict[str, Any] | None = None
    games: list[GameStatePatch] | None = None
    full_snapshot: bool = False
    patch_source: Literal["series_state", "series_state_delta"] = "series_state"
    incomplete_scopes: tuple[str, ...] = ()


class NormalizedEvent(StrictModel):
    """Canonical event with preserved source identity and typed state patch."""

    event_id: str
    event_type: str
    occurred_at: datetime
    series_id: str
    session_key: str | None = None
    session_ordinal: int | None = None
    session_status: Literal["confirmed", "ambiguous", "unknown"] = "unknown"
    sequence_number: int | None = None
    event_index: int | None = None
    actor: EntityRef | None = None
    action: str | None = None
    target: EntityRef | None = None
    game_id: str | None = None
    round_id: str | None = None
    attribution_status: Literal["explicit", "unassigned", "unknown", "conflicted"] = "unknown"
    payload: dict[str, Any] = Field(default_factory=dict)
    state_patch: SeriesStatePatch | None = None
    state_patch_source: Literal[
        "series_state", "series_state_delta", "invalid", "ambiguous"
    ] | None = None
    source: SourceRef
    reversal_of_event_id: str | None = None
    reversal_status: Literal[
        "not_reversal",
        "supported",
        "unsupported",
        "ambiguous",
        "applied",
        "rejected",
    ] = "not_reversal"

    @field_validator("occurred_at")
    @classmethod
    def require_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must be timezone-aware")
        return value.astimezone(timezone.utc)

    @field_validator("event_id", "series_id")
    @classmethod
    def nonblank_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("event identity must not be blank")
        return value

    @field_validator("sequence_number", "event_index")
    @classmethod
    def nonnegative_order(cls, value: int | None) -> int | None:
        if value is not None and value < 0:
            raise ValueError("ordering values must be non-negative")
        return value
