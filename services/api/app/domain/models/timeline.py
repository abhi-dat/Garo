"""Chronological timeline and cross-session ordering contracts."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import field_validator

from .ability import AbilityCast
from .event import StrictModel
from .position import PositionSnapshot


class TimelineEntry(StrictModel):
    """A canonical reference in a session-bound chronological timeline."""

    entry_id: str
    entry_type: Literal[
        "event",
        "position",
        "ability_cast",
        "game_lifecycle",
        "round_lifecycle",
    ]
    occurred_at: datetime
    session_key: str
    session_sequence: int | None = None
    event_index: int | None = None
    canonical_ref: str
    source_event_id: str | None = None
    uncertain_order: bool = False

    @field_validator("occurred_at")
    @classmethod
    def require_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must be timezone-aware")
        return value.astimezone(timezone.utc)

    @field_validator("session_sequence", "event_index")
    @classmethod
    def nonnegative_order(cls, value: int | None) -> int | None:
        if value is not None and value < 0:
            raise ValueError("ordering values must be non-negative")
        return value

    @field_validator("entry_id", "session_key", "canonical_ref")
    @classmethod
    def nonblank_timeline_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("timeline identity must not be blank")
        return value


class TimelinePage(StrictModel):
    """A bounded timeline page with explicit cross-session ordering status."""

    schema_version: Literal["1"] = "1"
    entries: tuple[TimelineEntry, ...] = ()
    position_records: tuple[PositionSnapshot, ...] = ()
    ability_cast_records: tuple[AbilityCast, ...] = ()
    next_cursor: str | None = None
    session_keys: tuple[str, ...] = ()
    global_order_status: Literal["established", "ambiguous", "partial", "session_bound"] = "session_bound"
