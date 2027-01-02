"""Evidence-based game and round lifecycle projection."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from app.domain.models import (
    Game,
    LifecycleProjection,
    NormalizedEvent,
    ReconstructionDiagnostic,
    Round,
    SourceRef,
)


_GAME_START = "series-started-game"
_GAME_END = "series-ended-game"
_GAME_WIN = "team-won-game"
_ROUND_START = "game-started-round"
_ROUND_END = "game-ended-round"
_ROUND_WIN = "team-won-round"


@dataclass
class _GameEvidence:
    series_id: str
    game_id: str
    session_key: str
    starts: list[SourceRef] = field(default_factory=list)
    ends: list[SourceRef] = field(default_factory=list)
    winners: list[tuple[str, SourceRef]] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)
    status: str = "unknown"


@dataclass
class _RoundEvidence:
    game_id: str
    round_id: str
    session_key: str
    starts: list[SourceRef] = field(default_factory=list)
    ends: list[SourceRef] = field(default_factory=list)
    winners: list[tuple[str, SourceRef]] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)
    status: str = "unknown"


def build_lifecycle(events: Iterable[NormalizedEvent]) -> LifecycleProjection:
    """Project supported lifecycle events without inventing identities or boundaries."""

    grouped: dict[tuple[str, str], list[NormalizedEvent]] = {}
    diagnostics: list[ReconstructionDiagnostic] = []
    for event in events:
        if event.session_status != "confirmed" or not event.session_key:
            if event.event_type in _lifecycle_types() or "!" in event.event_type:
                diagnostics.append(
                    _diagnostic(
                        event,
                        "unconfirmed_lifecycle_session",
                        "Lifecycle evidence from an unknown or ambiguous session was retained but not projected.",
                        "session",
                        event.session_key,
                    )
                )
            continue
        grouped.setdefault((event.series_id, event.session_key), []).append(event)

    all_games: list[Game] = []
    all_rounds: list[Round] = []
    for (series_id, session_key), session_events in sorted(grouped.items()):
        ordered = _ordered(session_events, diagnostics)
        games: dict[str, _GameEvidence] = {}
        rounds: dict[tuple[str, str], _RoundEvidence] = {}
        unmatched_starts: dict[str, list[NormalizedEvent]] = {}
        reversed_starts: set[str] = set()

        for event in ordered:
            if event.event_type == _GAME_START:
                game_id = event.game_id
                if game_id is None:
                    diagnostics.append(
                        _diagnostic(
                            event,
                            "game_start_missing_id",
                            "Game-start evidence has no explicit game ID.",
                            "session",
                            session_key,
                        )
                    )
                    continue
                game = games.setdefault(
                    game_id,
                    _GameEvidence(series_id, game_id, session_key),
                )
                game.starts.append(event.source)
                unmatched_starts.setdefault(game_id, []).append(event)
                if game.ends:
                    _contradict_game(
                        game,
                        event,
                        diagnostics,
                        "A game start followed explicit end evidence.",
                    )
                elif len(game.starts) > 1:
                    _contradict_game(
                        game,
                        event,
                        diagnostics,
                        "Multiple distinct game-start events identify the same game.",
                    )
                else:
                    game.status = "started"
                continue

            if event.event_type in (_GAME_END, _GAME_WIN):
                game_id = event.game_id
                if game_id is None:
                    diagnostics.append(
                        _diagnostic(
                            event,
                            "game_lifecycle_missing_id",
                            "Game lifecycle evidence has no explicit game ID.",
                            "session",
                            session_key,
                        )
                    )
                    continue
                game = games.setdefault(
                    game_id,
                    _GameEvidence(series_id, game_id, session_key),
                )
                if event.event_type == _GAME_END:
                    game.ends.append(event.source)
                    if game.starts:
                        if game.status != "contradictory":
                            game.status = "finished"
                    else:
                        if game.status != "contradictory":
                            game.status = "incomplete"
                        game.diagnostics.append("game_end_without_start")
                        diagnostics.append(
                            _diagnostic(
                                event,
                                "game_end_without_start",
                                "Game end is explicit, but no matching start evidence exists.",
                                "game",
                                game_id,
                            )
                        )
                else:
                    _record_winner(game, event, diagnostics)
                continue

            if event.event_type in (_ROUND_START, _ROUND_END, _ROUND_WIN):
                round_id = event.round_id
                game_id = event.game_id or _unique_active_game(games)
                if round_id is None:
                    diagnostics.append(
                        _diagnostic(
                            event,
                            "round_lifecycle_missing_id",
                            "Round lifecycle evidence has no explicit round ID.",
                            "game" if game_id else "session",
                            game_id or session_key,
                        )
                    )
                    continue
                if game_id is None:
                    diagnostics.append(
                        _diagnostic(
                            event,
                            "round_lifecycle_game_unassigned",
                            "Round evidence cannot be assigned to one explicitly started active game.",
                            "round",
                            round_id,
                        )
                    )
                    continue
                games.setdefault(
                    game_id,
                    _GameEvidence(series_id, game_id, session_key),
                )
                round_state = rounds.setdefault(
                    (game_id, round_id),
                    _RoundEvidence(game_id, round_id, session_key),
                )
                if event.event_type == _ROUND_START:
                    round_state.starts.append(event.source)
                    if round_state.ends:
                        _contradict_round(
                            round_state,
                            event,
                            diagnostics,
                            "A round start followed explicit end evidence.",
                        )
                    elif len(round_state.starts) > 1:
                        _contradict_round(
                            round_state,
                            event,
                            diagnostics,
                            "Multiple distinct start events identify the same round.",
                        )
                    else:
                        round_state.status = "started"
                elif event.event_type == _ROUND_END:
                    round_state.ends.append(event.source)
                    if round_state.starts:
                        if round_state.status != "contradictory":
                            round_state.status = "finished"
                    else:
                        if round_state.status != "contradictory":
                            round_state.status = "incomplete"
                        round_state.diagnostics.append("round_end_without_start")
                        diagnostics.append(
                            _diagnostic(
                                event,
                                "round_end_without_start",
                                "Round end is explicit, but no matching start evidence exists.",
                                "round",
                                round_id,
                            )
                        )
                else:
                    _record_round_winner(round_state, event, diagnostics)
                continue

            if "!" in event.event_type:
                _apply_game_reversal(
                    event,
                    games,
                    unmatched_starts,
                    reversed_starts,
                    diagnostics,
                )
                continue

            if event.event_type == "grid-ended-feed":
                for game in games.values():
                    if game.status == "started":
                        game.status = "incomplete"
                        game.diagnostics.append("session_ended_before_game_end")
                for round_state in rounds.values():
                    if round_state.status == "started":
                        round_state.status = "incomplete"
                        round_state.diagnostics.append("session_ended_before_round_end")

        for game_id, game in games.items():
            if game.status == "started":
                unfinished_rounds = [
                    item
                    for (round_game_id, _), item in rounds.items()
                    if round_game_id == game_id and item.status == "started"
                ]
                if game.ends:
                    for item in unfinished_rounds:
                        item.status = "incomplete"
                        item.diagnostics.append("game_finished_before_round_end")

            winner_ids = {team_id for team_id, _ in game.winners}
            winner_team_id = next(iter(winner_ids)) if len(winner_ids) == 1 else None
            all_games.append(
                Game(
                    game_id=game.game_id,
                    series_id=game.series_id,
                    session_key=game.session_key,
                    lifecycle_status=game.status,
                    winner_team_id=winner_team_id,
                    starts=tuple(game.starts),
                    ends=tuple(game.ends),
                    winner_events=tuple(source for _, source in game.winners),
                    diagnostics=tuple(game.diagnostics),
                )
            )

        all_rounds.extend(_freeze_round(item) for item in rounds.values())

    return LifecycleProjection(
        games=tuple(sorted(all_games, key=lambda item: (item.session_key or "", item.game_id))),
        rounds=tuple(
            sorted(
                all_rounds,
                key=lambda item: (
                    item.session_key or "",
                    item.game_id,
                    item.round_id,
                ),
            )
        ),
        diagnostics=tuple(diagnostics),
    )


def _ordered(
    events: list[NormalizedEvent],
    diagnostics: list[ReconstructionDiagnostic],
) -> list[NormalizedEvent]:
    valid: list[NormalizedEvent] = []
    for event in events:
        if event.sequence_number is None or event.event_index is None:
            diagnostics.append(
                _diagnostic(
                    event,
                    "lifecycle_missing_session_order",
                    "Lifecycle event lacks session-local ordering evidence.",
                    "session",
                    event.session_key,
                )
            )
            continue
        valid.append(event)
    return sorted(
        valid,
        key=lambda event: (
            event.sequence_number,
            event.event_index,
            event.occurred_at,
            event.event_id,
        ),
    )


def _unique_active_game(games: dict[str, _GameEvidence]) -> str | None:
    active = [
        game_id
        for game_id, game in games.items()
        if game.status == "started" and not game.ends
    ]
    return active[0] if len(active) == 1 else None


def _record_winner(
    game: _GameEvidence,
    event: NormalizedEvent,
    diagnostics: list[ReconstructionDiagnostic],
) -> None:
    team_id = (
        event.actor.source_id
        if event.actor is not None and event.actor.entity_type == "team"
        else None
    )
    if team_id is None:
        diagnostics.append(
            _diagnostic(
                event,
                "game_winner_missing_team",
                "Game winner event has no explicit team actor ID.",
                "game",
                game.game_id,
            )
        )
        return
    game.winners.append((team_id, event.source))
    if len({winner for winner, _ in game.winners}) > 1:
        _contradict_game(
            game,
            event,
            diagnostics,
            "Conflicting teams have explicit game-winner evidence.",
        )


def _record_round_winner(
    round_state: _RoundEvidence,
    event: NormalizedEvent,
    diagnostics: list[ReconstructionDiagnostic],
) -> None:
    team_id = (
        event.actor.source_id
        if event.actor is not None and event.actor.entity_type == "team"
        else None
    )
    if team_id is None:
        diagnostics.append(
            _diagnostic(
                event,
                "round_winner_missing_team",
                "Round winner event has no explicit team actor ID.",
                "round",
                round_state.round_id,
            )
        )
        return
    round_state.winners.append((team_id, event.source))
    if len({winner for winner, _ in round_state.winners}) > 1:
        _contradict_round(
            round_state,
            event,
            diagnostics,
            "Conflicting teams have explicit round-winner evidence.",
        )


def _apply_game_reversal(
    event: NormalizedEvent,
    games: dict[str, _GameEvidence],
    unmatched_starts: dict[str, list[NormalizedEvent]],
    reversed_starts: set[str],
    diagnostics: list[ReconstructionDiagnostic],
) -> None:
    if event.event_type != "series-!started-game" or event.game_id is None:
        if event.game_id in games:
            games[event.game_id].status = "contradictory"
            games[event.game_id].diagnostics.append("unsupported_game_reversal")
        diagnostics.append(
            _diagnostic(
                event,
                "unsupported_game_reversal",
                "Reversal was preserved but has no supported lifecycle inverse.",
                "game" if event.game_id else "session",
                event.game_id or event.session_key,
            )
        )
        return
    candidates = [
        start
        for start in unmatched_starts.get(event.game_id, ())
        if start.event_id not in reversed_starts
        and (
            event.reversal_of_event_id is None
            or event.reversal_of_event_id == start.event_id
        )
    ]
    game = games.get(event.game_id)
    if len(candidates) != 1 or game is None:
        diagnostics.append(
            _diagnostic(
                event,
                "unresolved_game_reversal",
                "Game-start reversal did not identify one unmatched preceding start.",
                "game",
                event.game_id,
            )
        )
        if game is not None:
            game.status = "contradictory"
            game.diagnostics.append("unresolved_game_reversal")
        return
    reversed_starts.add(candidates[0].event_id)
    game.status = "rolled_back"
    game.diagnostics.append("game_start_rolled_back")


def _contradict_game(
    game: _GameEvidence,
    event: NormalizedEvent,
    diagnostics: list[ReconstructionDiagnostic],
    message: str,
) -> None:
    game.status = "contradictory"
    game.diagnostics.append(message)
    diagnostics.append(
        _diagnostic(event, "contradictory_game_lifecycle", message, "game", game.game_id)
    )


def _contradict_round(
    round_state: _RoundEvidence,
    event: NormalizedEvent,
    diagnostics: list[ReconstructionDiagnostic],
    message: str,
) -> None:
    round_state.status = "contradictory"
    round_state.diagnostics.append(message)
    diagnostics.append(
        _diagnostic(
            event,
            "contradictory_round_lifecycle",
            message,
            "round",
            round_state.round_id,
        )
    )


def _freeze_round(state: _RoundEvidence) -> Round:
    winner_ids = {team_id for team_id, _ in state.winners}
    return Round(
        round_id=state.round_id,
        game_id=state.game_id,
        session_key=state.session_key,
        status=state.status,
        winner_team_id=next(iter(winner_ids)) if len(winner_ids) == 1 else None,
        starts=tuple(state.starts),
        ends=tuple(state.ends),
        winner_events=tuple(source for _, source in state.winners),
        diagnostics=tuple(state.diagnostics),
    )


def _lifecycle_types() -> set[str]:
    return {
        _GAME_START,
        _GAME_END,
        _GAME_WIN,
        _ROUND_START,
        _ROUND_END,
        _ROUND_WIN,
    }


def _diagnostic(
    event: NormalizedEvent,
    code: str,
    message: str,
    scope: str,
    scope_id: str | None,
) -> ReconstructionDiagnostic:
    valid_scope = (
        scope
        if scope in {"series", "session", "game", "round", "player", "position", "timeline"}
        else "session"
    )
    return ReconstructionDiagnostic(
        code=code,
        severity="warning",
        scope=valid_scope,
        scope_id=scope_id,
        source_event_ids=(event.event_id,),
        message=message,
    )
