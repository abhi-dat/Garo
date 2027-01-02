"""Game-scoped reconstruction result contracts."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from .ability import AbilityCast
from .event import NormalizedEvent, SourceRef, StrictModel
from .match import FeedSession, Game, Player
from .position import PositionSnapshot
from .provenance import ProvenancedValue, ReconstructionDiagnostic
from .round import Round
from .timeline import TimelinePage


class StateProjection(StrictModel):
    """Session-scoped series-state projection with separate membership and history."""

    series_id: str
    session_key: str
    memberships: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    collection_status: dict[
        str, Literal["known", "partial", "unknown", "conflicted", "stale"]
    ] = Field(default_factory=dict)
    historical_memberships: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    membership_sources: dict[str, tuple[SourceRef, ...]] = Field(default_factory=dict)
    values: dict[str, ProvenancedValue] = Field(default_factory=dict)
    value_history: dict[str, tuple[ProvenancedValue, ...]] = Field(default_factory=dict)
    trusted: bool = True
    diagnostics: tuple[ReconstructionDiagnostic, ...] = ()


class StateReductionResult(StrictModel):
    """All independently reduced feed sessions and unassigned diagnostics."""

    sessions: tuple[StateProjection, ...] = ()
    diagnostics: tuple[ReconstructionDiagnostic, ...] = ()


class LifecycleProjection(StrictModel):
    """Session-aware game and round lifecycle records with source evidence."""

    games: tuple[Game, ...] = ()
    rounds: tuple[Round, ...] = ()
    diagnostics: tuple[ReconstructionDiagnostic, ...] = ()


class ReconstructionResult(StrictModel):
    """A game-scoped, source-traceable reconstruction with no tactical findings."""

    series_id: str
    game_id: str
    session_keys: tuple[str, ...] = ()
    sessions: tuple[FeedSession, ...] = ()
    game: Game
    rounds: tuple[Round, ...] = ()
    players: tuple[Player, ...] = ()
    state: StateProjection | None = None
    events: tuple[NormalizedEvent, ...] = ()
    positions: tuple[PositionSnapshot, ...] = ()
    ability_casts: tuple[AbilityCast, ...] = ()
    timeline: TimelinePage = Field(default_factory=TimelinePage)
    completeness: Literal["complete", "partial", "unknown"] = "unknown"
    trusted: bool = True
    diagnostics: tuple[ReconstructionDiagnostic, ...] = ()


class GameDetail(StrictModel):
    """Safe game response containing canonical records, not raw state or event payloads."""

    schema_version: Literal["1"] = "1"
    series_id: str
    game_id: str
    game: Game
    rounds: tuple[Round, ...] = ()
    players: tuple[str, ...] = ()
    unattributed_ability_casts: tuple[AbilityCast, ...] = ()
    timeline: TimelinePage = Field(default_factory=TimelinePage)
    completeness: Literal["complete", "partial", "unknown"] = "unknown"
    trusted: bool = True
    diagnostics: tuple[ReconstructionDiagnostic, ...] = ()
