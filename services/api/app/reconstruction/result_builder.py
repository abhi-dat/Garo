"""Compose a selected game's canonical reconstruction from series-wide evidence."""

from __future__ import annotations

from collections.abc import Iterable

from pydantic import ValidationError

from app.domain.models import (
    AbilityCast,
    CoordinateCalibration,
    FeedSession,
    Game,
    GameDetail,
    MapBounds,
    NormalizedEvent,
    Player,
    PositionSnapshot,
    ReconstructionDiagnostic,
    ReconstructionResult,
)
from app.ingestion.ability_reader import (
    AbilityReaderDiagnostic,
    AbilitySupplementRecord,
)

from .ability_builder import project_ability_casts
from .coordinates import transform_coordinates
from .position_builder import project_positions
from .round_builder import build_lifecycle
from .state_reducer import reduce_state
from .timeline_builder import build_timeline_page
from .identity import player_ref_for


def build_reconstruction_result(
    series_id: str,
    game_id: str,
    events: Iterable[NormalizedEvent],
    *,
    map_name: str | None = None,
    sessions: Iterable[FeedSession] = (),
    ability_records: Iterable[AbilitySupplementRecord | AbilityReaderDiagnostic] = (),
    diagnostics: Iterable[ReconstructionDiagnostic] = (),
    calibration: CoordinateCalibration | None = None,
) -> ReconstructionResult:
    """Reduce full series context before selecting the requested game's output."""

    event_list = tuple(events)
    session_list = tuple(sessions)
    lifecycle = build_lifecycle(event_list)
    state_result = reduce_state(event_list)
    lifecycle_games = tuple(
        game
        for game in lifecycle.games
        if game.series_id == series_id and game.game_id == game_id
    )
    relevant_sessions = {
        game.session_key for game in lifecycle_games if game.session_key is not None
    }
    if not relevant_sessions:
        relevant_sessions = {
            event.session_key
            for event in event_list
            if event.session_key is not None
            and event.series_id == series_id
            and (
                event.game_id == game_id
                or _patch_contains_game(event, game_id)
            )
        }

    result_diagnostics = list(diagnostics)
    result_diagnostics.extend(lifecycle.diagnostics)
    result_diagnostics.extend(state_result.diagnostics)
    matched_states = tuple(
        state
        for state in state_result.sessions
        if state.series_id == series_id and state.session_key in relevant_sessions
    )
    state = matched_states[0] if len(matched_states) == 1 else None
    if len(matched_states) > 1:
        result_diagnostics.append(
            ReconstructionDiagnostic(
                code="game_state_multiple_sessions",
                severity="warning",
                scope="game",
                scope_id=game_id,
                message="The selected game has state evidence in multiple feed sessions.",
            )
        )

    if len(lifecycle_games) == 1:
        game = lifecycle_games[0].model_copy(
            update={"map_name": map_name or lifecycle_games[0].map_name}
        )
    else:
        statuses = {item.lifecycle_status for item in lifecycle_games}
        lifecycle_status = (
            next(iter(statuses))
            if len(statuses) == 1
            else "contradictory"
            if lifecycle_games
            else "unknown"
        )
        game = Game(
            game_id=game_id,
            series_id=series_id,
            session_key=next(iter(relevant_sessions)) if len(relevant_sessions) == 1 else None,
            map_name=map_name,
            lifecycle_status=lifecycle_status,
            starts=tuple(source for item in lifecycle_games for source in item.starts),
            ends=tuple(source for item in lifecycle_games for source in item.ends),
            winner_events=tuple(
                source for item in lifecycle_games for source in item.winner_events
            ),
            diagnostics=tuple(
                sorted({message for item in lifecycle_games for message in item.diagnostics})
            ),
        )
        if len(lifecycle_games) > 1:
            result_diagnostics.append(
                ReconstructionDiagnostic(
                    code="game_identity_multiple_sessions",
                    severity="warning",
                    scope="game",
                    scope_id=game_id,
                    source_event_ids=tuple(
                        source.event_id
                        for item in lifecycle_games
                        for source in item.starts + item.ends
                    ),
                    message="The same source game ID appears in multiple feed sessions.",
                )
            )

    rolled_back_game_sessions = {
        (item.session_key, item.game_id)
        for item in lifecycle_games
        if item.lifecycle_status == "rolled_back"
    }
    all_rounds = tuple(
        item
        for item in lifecycle.rounds
        if item.game_id == game_id and item.session_key in relevant_sessions
        and (item.session_key, item.game_id) not in rolled_back_game_sessions
    )
    round_ids = tuple(item.round_id for item in all_rounds)
    game = game.model_copy(update={"round_ids": round_ids})

    position_projection = project_positions(event_list, lifecycle.games)
    selected_players = _selected_players(event_list, series_id, game_id, position_projection.players)
    game = game.model_copy(
        update={"player_refs": tuple(player.player_ref for player in selected_players)}
    )
    position_values = tuple(
        position
        for position in position_projection.positions
        if position.game_id == game_id
        and (not relevant_sessions or position.session_key in relevant_sessions)
    )
    bounds = _state_bounds(state, game_id)
    transformed_positions: list[PositionSnapshot] = []
    for position in position_values:
        if position.raw_cm is None:
            transformed_positions.append(position.model_copy(update={"bounds_status": "unavailable"}))
            continue
        transformed = transform_coordinates(
            position.raw_cm,
            bounds,
            calibration=calibration,
            map_name=map_name,
        )
        for warning in transformed.warnings:
            result_diagnostics.append(
                ReconstructionDiagnostic(
                    code=warning.replace("-", "_"),
                    severity="warning",
                    scope="position",
                    scope_id=position.player_ref,
                    source_event_ids=tuple(
                        source.event_id for source in position.sources
                    ),
                    message=warning.replace("-", " "),
                )
            )
        transformed_positions.append(
            position.model_copy(
                update={
                    "bounds_normalized": transformed.bounds_normalized,
                    "visual_coordinate": transformed.visual_coordinate,
                    "calibration_version": transformed.calibration_version,
                    "bounds_status": transformed.bounds_status,
                }
            )
        )

    ability_projection = project_ability_casts(ability_records, event_list)
    casts = tuple(
        cast
        for cast in ability_projection.casts
        if cast.game_id == game_id
        and (
            cast.session_key is None
            or not relevant_sessions
            or cast.session_key in relevant_sessions
        )
    )
    result_diagnostics.extend(position_projection.diagnostics)
    result_diagnostics.extend(ability_projection.diagnostics)

    selected_events = tuple(
        event
        for event in event_list
        if event.series_id == series_id
        and (
            event.game_id == game_id
            or _patch_contains_game(event, game_id)
        )
        and (not relevant_sessions or event.session_key in relevant_sessions)
    )
    timeline = _initial_timeline(
        selected_events,
        tuple(transformed_positions),
        casts,
        game_id,
        tuple(sorted(relevant_sessions)),
        result_diagnostics,
    )
    trusted = state.trusted if state is not None else False
    completeness = (
        "complete"
        if trusted
        and game.lifecycle_status == "finished"
        and all(item.status == "finished" for item in all_rounds)
        else "partial"
        if selected_events or lifecycle_games
        else "unknown"
    )
    return ReconstructionResult(
        series_id=series_id,
        game_id=game_id,
        session_keys=tuple(sorted(relevant_sessions)),
        sessions=tuple(
            session
            for session in session_list
            if session.session_key in relevant_sessions
        ),
        game=game,
        rounds=all_rounds,
        players=selected_players,
        state=state,
        events=selected_events,
        positions=tuple(transformed_positions),
        ability_casts=casts,
        timeline=timeline,
        completeness=completeness,
        trusted=trusted,
        diagnostics=tuple(_deduplicate_diagnostics(result_diagnostics)),
    )


def game_detail(result: ReconstructionResult) -> GameDetail:
    """Create the API-safe game response without exposing GRID player IDs or state."""

    public_diagnostics = []
    for diagnostic in result.diagnostics:
        if diagnostic.scope == "player" and diagnostic.scope_id:
            player_id = diagnostic.scope_id.rsplit("/players/", 1)[-1].split("/", 1)[0]
            diagnostic = diagnostic.model_copy(
                update={
                    "scope_id": player_ref_for(result.series_id, player_id),
                }
            )
        public_diagnostics.append(diagnostic)
    return GameDetail(
        series_id=result.series_id,
        game_id=result.game_id,
        game=result.game,
        rounds=result.rounds,
        players=tuple(player.player_ref for player in result.players),
        unattributed_ability_casts=tuple(
            cast
            for cast in result.ability_casts
            if cast.session_key is None or cast.join_status != "joined"
        )[:100],
        timeline=result.timeline,
        completeness=result.completeness,
        trusted=result.trusted,
        diagnostics=tuple(public_diagnostics[:100])
        + (
            (
                ReconstructionDiagnostic(
                    code="additional_diagnostics_omitted",
                    severity="warning",
                    scope="series",
                    message="Additional diagnostics were omitted to keep the response bounded.",
                ),
            )
            if len(public_diagnostics) > 100
            else ()
        ),
    )


def _patch_contains_game(event: NormalizedEvent, game_id: str) -> bool:
    return event.state_patch is not None and any(
        game.game_id == game_id for game in event.state_patch.games or ()
    )


def _selected_players(
    events: tuple[NormalizedEvent, ...],
    series_id: str,
    game_id: str,
    projected: tuple[Player, ...],
) -> tuple[Player, ...]:
    player_ids = {
        player.player_id
        for event in events
        if event.series_id == series_id and _patch_contains_game(event, game_id)
        for game in event.state_patch.games or ()
        if game.game_id == game_id
        for team in game.teams or ()
        for player in team.players or ()
    }
    return tuple(
        player
        for player in projected
        if player.source_player_id in player_ids
    )


def _state_bounds(state, game_id: str) -> MapBounds | None:
    if state is None:
        return None
    value = state.values.get(f"games/{game_id}/map_bounds")
    if value is None or value.status != "known" or not isinstance(value.value, dict):
        return None
    try:
        return MapBounds.model_validate(value.value)
    except (ValidationError, TypeError, ValueError):
        return None


def _initial_timeline(
    events: tuple[NormalizedEvent, ...],
    positions: tuple[PositionSnapshot, ...],
    casts: tuple[AbilityCast, ...],
    game_id: str,
    session_keys: tuple[str, ...],
    diagnostics: list[ReconstructionDiagnostic],
):
    if not session_keys:
        return build_timeline_page(
            events, positions, casts, game_id=game_id, limit=1
        ).page
    if len(session_keys) == 1:
        projection = build_timeline_page(
            events,
            positions,
            casts,
            game_id=game_id,
            session_id=session_keys[0],
            available_sessions=session_keys,
        )
        diagnostics.extend(projection.diagnostics)
        return projection.page
    projection = build_timeline_page(
        events,
        positions,
        casts,
        game_id=game_id,
        session_id=session_keys[0],
        available_sessions=session_keys,
        limit=1,
    )
    diagnostics.extend(projection.diagnostics)
    return projection.page.model_copy(
        update={
            "entries": (),
            "position_records": (),
            "ability_cast_records": (),
            "next_cursor": None,
            "session_keys": session_keys,
        }
    )


def _deduplicate_diagnostics(
    diagnostics: Iterable[ReconstructionDiagnostic],
) -> list[ReconstructionDiagnostic]:
    unique: dict[tuple[object, ...], ReconstructionDiagnostic] = {}
    for item in diagnostics:
        key = (
            item.code,
            item.scope,
            item.scope_id,
            item.source_event_ids,
            item.message,
        )
        unique.setdefault(key, item)
    return list(unique.values())
