"""Game-scoped reconstruction result contracts."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from .ability import AbilityCast
from .event import NormalizedEvent, StrictModel
from .match import FeedSession, Game, Player
from .position import PositionSnapshot
from .provenance import ReconstructionDiagnostic
from .round import Round
from .timeline import TimelinePage


class ReconstructionResult(StrictModel):
    """A game-scoped, source-traceable reconstruction with no tactical findings."""

    series_id: str
    game_id: str
    session_keys: tuple[str, ...] = ()
    sessions: tuple[FeedSession, ...] = ()
    game: Game
    rounds: tuple[Round, ...] = ()
    players: tuple[Player, ...] = ()
    events: tuple[NormalizedEvent, ...] = ()
    positions: tuple[PositionSnapshot, ...] = ()
    ability_casts: tuple[AbilityCast, ...] = ()
    timeline: TimelinePage = Field(default_factory=TimelinePage)
    completeness: Literal["complete", "partial", "unknown"] = "unknown"
    trusted: bool = True
    diagnostics: tuple[ReconstructionDiagnostic, ...] = ()
