"""Point-in-time player position and opaque player-reference projection."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable

from pydantic import ValidationError

from app.domain.models import (
    Game,
    NormalizedEvent,
    Player,
    Point2,
    PositionSnapshot,
    ReconstructionDiagnostic,
)

from .identity import player_ref_for


@dataclass(frozen=True)
class PositionProjection:
    """Projected player identities, observed snapshots, and safe diagnostics."""

    players: tuple[Player, ...]
    positions: tuple[PositionSnapshot, ...]
    diagnostics: tuple[ReconstructionDiagnostic, ...]


def project_positions(
    events: Iterable[NormalizedEvent],
    games: Iterable[Game] = (),
) -> PositionProjection:
    """Extract only positions explicitly represented in canonical state patches."""

    ordered, diagnostics = _ordered(events)
    rolled_back = {
        (game.session_key or "", game.game_id)
        for game in games
        if game.lifecycle_status == "rolled_back"
    }
    active_games: dict[str, set[str]] = {}
    active_rounds: dict[tuple[str, str], str] = {}
    players: dict[tuple[str, str], Player] = {}
    positions: list[PositionSnapshot] = []

    for event in ordered:
        if event.session_key is None:
            continue
        if event.event_type == "series-started-game" and event.game_id:
            active_games.setdefault(event.session_key, set()).add(event.game_id)
        if event.event_type == "series-ended-game" and event.game_id:
            active_games.setdefault(event.session_key, set()).discard(event.game_id)

        lifecycle_game_id = event.game_id
        if lifecycle_game_id is None:
            active = active_games.get(event.session_key, set())
            if len(active) == 1:
                lifecycle_game_id = next(iter(active))
        if event.event_type == "game-started-round" and event.round_id and lifecycle_game_id:
            active_rounds[(event.session_key, lifecycle_game_id)] = event.round_id

        patch = event.state_patch
        if patch is not None:
            for game_patch in patch.games or ():
                game_id = game_patch.game_id
                if (event.session_key, game_id) in rolled_back:
                    continue
                for team in game_patch.teams or ():
                    for player_patch in team.players or ():
                        player_ref = player_ref_for(event.series_id, player_patch.player_id)
                        player_key = (event.series_id, player_patch.player_id)
                        players[player_key] = Player(
                            source_player_id=player_patch.player_id,
                            player_ref=player_ref,
                            team_id=team.team_id,
                            display_label=player_patch.name,
                        )

                        player_path = (
                            f"games/{game_id}/teams/{team.team_id}/players/"
                            f"{player_patch.player_id}"
                        )
                        position_path = f"{player_path}/position"
                        position_explicit = "position" in player_patch.model_fields_set
                        invalid_position = position_path in patch.incomplete_scopes
                        if not position_explicit and not patch.full_snapshot and not invalid_position:
                            continue

                        if invalid_position:
                            raw_point = None
                            observation_status = "invalid"
                            diagnostics.append(
                                _diagnostic(
                                    event,
                                    "invalid_player_position",
                                    "The source position representation is invalid.",
                                    "position",
                                    player_ref,
                                )
                            )
                        elif not position_explicit:
                            raw_point = None
                            observation_status = "unknown"
                        elif player_patch.position is None:
                            raw_point = None
                            observation_status = "missing"
                        else:
                            raw_point = _point(player_patch.position)
                            observation_status = "observed" if raw_point else "invalid"
                            if raw_point is None:
                                diagnostics.append(
                                    _diagnostic(
                                        event,
                                        "invalid_player_position",
                                        "The source position is missing finite x/y coordinates.",
                                        "position",
                                        player_ref,
                                    )
                                )

                        round_id = event.round_id or active_rounds.get(
                            (event.session_key, game_id)
                        )
                        positions.append(
                            PositionSnapshot(
                                player_ref=player_ref,
                                game_id=game_id,
                                round_id=round_id,
                                session_key=event.session_key,
                                occurred_at=event.occurred_at,
                                raw_cm=raw_point,
                                bounds_status="unknown",
                                observation_status=observation_status,
                                sources=(event.source,),
                            )
                        )

        if event.event_type == "game-ended-round" and event.round_id:
            game_id = event.game_id or lifecycle_game_id
            if game_id:
                key = (event.session_key, game_id)
                if active_rounds.get(key) == event.round_id:
                    active_rounds.pop(key, None)

        if event.event_type == "series-ended-game" and event.game_id:
            active_rounds.pop((event.session_key, event.game_id), None)

    return PositionProjection(
        players=tuple(
            players[key]
            for key in sorted(players)
        ),
        positions=tuple(positions),
        diagnostics=tuple(diagnostics),
    )


def _point(value: dict[str, object]) -> Point2 | None:
    x = value.get("x")
    y = value.get("y")
    if (
        isinstance(x, bool)
        or isinstance(y, bool)
        or not isinstance(x, (int, float))
        or not isinstance(y, (int, float))
        or not math.isfinite(float(x))
        or not math.isfinite(float(y))
    ):
        return None
    try:
        return Point2(x=float(x), y=float(y))
    except ValidationError:
        return None


def _ordered(
    events: Iterable[NormalizedEvent],
) -> tuple[list[NormalizedEvent], list[ReconstructionDiagnostic]]:
    grouped: dict[tuple[str, str], list[NormalizedEvent]] = {}
    diagnostics: list[ReconstructionDiagnostic] = []
    for event in events:
        if event.session_status != "confirmed" or not event.session_key:
            diagnostics.append(
                _diagnostic(
                    event,
                    "unconfirmed_position_session",
                    "Position evidence from an unknown or ambiguous session was not projected.",
                    "session",
                    event.session_key,
                )
            )
            continue
        grouped.setdefault((event.series_id, event.session_key), []).append(event)

    ordered: list[NormalizedEvent] = []
    for (_, session_key), session_events in sorted(grouped.items()):
        for event in session_events:
            if event.sequence_number is None or event.event_index is None:
                diagnostics.append(
                    _diagnostic(
                        event,
                        "position_missing_session_order",
                        "Position evidence lacked valid session-local ordering.",
                        "session",
                        session_key,
                    )
                )
            else:
                ordered.append(event)
    ordered.sort(
        key=lambda event: (
            event.session_key or "",
            event.sequence_number if event.sequence_number is not None else -1,
            event.event_index if event.event_index is not None else -1,
            event.occurred_at,
            event.event_id,
        )
    )
    return ordered, diagnostics


def _diagnostic(
    event: NormalizedEvent,
    code: str,
    message: str,
    scope: str,
    scope_id: str | None,
) -> ReconstructionDiagnostic:
    return ReconstructionDiagnostic(
        code=code,
        severity="warning",
        scope=scope,
        scope_id=scope_id,
        source_event_ids=(event.event_id,),
        message=message,
    )
