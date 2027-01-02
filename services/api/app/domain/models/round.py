"""Round lifecycle model with explicit source evidence."""

from __future__ import annotations

from typing import Literal

from pydantic import field_validator

from .event import SourceRef, StrictModel


class Round(StrictModel):
    """Round identified by its explicit GRID ID, never by an inferred ordinal."""

    schema_version: Literal["1"] = "1"
    round_id: str
    game_id: str
    session_key: str | None = None
    ordinal: int | None = None
    status: Literal[
        "unknown", "started", "finished", "incomplete", "contradictory"
    ] = "unknown"
    winner_team_id: str | None = None
    starts: tuple[SourceRef, ...] = ()
    ends: tuple[SourceRef, ...] = ()
    winner_events: tuple[SourceRef, ...] = ()
    diagnostics: tuple[str, ...] = ()

    @field_validator("round_id", "game_id")
    @classmethod
    def nonblank_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("round and game identities must not be blank")
        return value
