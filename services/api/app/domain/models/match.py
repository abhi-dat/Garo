"""Series, feed-session, game, and player domain models."""

from __future__ import annotations

from typing import Literal

from pydantic import field_validator

from .event import SourceRef, StrictModel


class FeedSession(StrictModel):
    """A session identified only from confirmed feed start boundaries."""

    session_key: str | None = None
    series_id: str
    ordinal: int | None = None
    metadata_session: str | None = None
    status: Literal["confirmed", "ambiguous", "unknown"] = "unknown"
    started: bool = False
    ended: bool = False
    diagnostics: tuple[str, ...] = ()

    @field_validator("series_id")
    @classmethod
    def nonblank_series(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("series_id must not be blank")
        return value


class Player(StrictModel):
    """Player identity for internal joins and opaque API presentation."""

    source_player_id: str
    player_ref: str
    team_id: str | None = None
    display_label: str | None = None

    @field_validator("source_player_id", "player_ref")
    @classmethod
    def nonblank_player_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("player identity must not be blank")
        return value


class RoundRef(StrictModel):
    """Round identity is the explicit GRID source ID."""

    round_id: str
    game_id: str
    session_key: str
    ordinal: int | None = None


class Game(StrictModel):
    """One map/game within a series and feed session."""

    schema_version: Literal["1"] = "1"
    game_id: str
    series_id: str
    session_key: str | None = None
    map_name: str | None = None
    lifecycle_status: Literal[
        "unknown", "started", "finished", "incomplete", "contradictory", "rolled_back"
    ] = "unknown"
    round_ids: tuple[str, ...] = ()
    player_refs: tuple[str, ...] = ()
    map_calibration_version: str | None = None
    winner_team_id: str | None = None
    starts: tuple[SourceRef, ...] = ()
    ends: tuple[SourceRef, ...] = ()
    winner_events: tuple[SourceRef, ...] = ()
    diagnostics: tuple[str, ...] = ()

    @field_validator("game_id", "series_id")
    @classmethod
    def nonblank_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("game and series identities must not be blank")
        return value


class Match(StrictModel):
    """Series-level catalog projection, not a single-map result."""

    schema_version: Literal["1"] = "1"
    series_id: str
    title: str | None = None
    game_ids: tuple[str, ...] = ()
    sessions: tuple[FeedSession, ...] = ()
    completeness: Literal["complete", "partial", "unknown"] = "unknown"
    diagnostics: tuple[str, ...] = ()

    @field_validator("series_id")
    @classmethod
    def nonblank_series(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("series_id must not be blank")
        return value
