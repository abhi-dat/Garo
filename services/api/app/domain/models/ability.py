"""Ability-cast supplement domain model."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import field_validator, model_validator

from .event import SourceRef, StrictModel
from .position import Point3


class AbilityCast(StrictModel):
    """Cast-centred supplement sample, separate from ordinary position snapshots."""

    cast_event_id: str | None = None
    supplement_source_id: str | None = None
    series_id: str | None = None
    player_ref: str | None = None
    game_id: str | None = None
    round_id: str | None = None
    ability: str | None = None
    slot: str | None = None
    session_key: str | None = None
    occurred_at: datetime | None = None
    position_xyz: Point3 | None = None
    quality: Literal[
        "ok",
        "gap_exceeded",
        "missing_after",
        "missing_before",
        "missing_both",
        "unknown",
    ] = "unknown"
    position_status: Literal["usable", "unusable", "missing", "invalid", "unknown"] = "unknown"
    in_grid: bool | None = None
    join_status: Literal[
        "joined", "not_in_grid", "unmatched", "ambiguous", "unknown"
    ] = "unknown"
    sources: tuple[SourceRef, ...] = ()
    diagnostics: tuple[str, ...] = ()

    @field_validator("occurred_at")
    @classmethod
    def require_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must be timezone-aware")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def joined_cast_requires_source_event(self) -> "AbilityCast":
        if self.join_status == "joined" and not self.cast_event_id:
            raise ValueError("joined ability casts require a GRID source event ID")
        return self

    @field_validator("cast_event_id")
    @classmethod
    def cast_event_id_nonblank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("cast_event_id must not be blank")
        return value
