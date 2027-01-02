"""Deterministic, session-scoped GRID series-state reduction."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Literal

from app.domain.models import (
    GameStatePatch,
    NormalizedEvent,
    PlayerStatePatch,
    Provenance,
    ProvenancedValue,
    ReconstructionDiagnostic,
    SeriesStatePatch,
    SourceRef,
    StateProjection,
    StateReductionResult,
    TeamStatePatch,
)


_Scope = Literal["series", "game", "team", "player"]
_ValueStatus = Literal["known", "unknown", "conflicted", "stale"]
_CollectionStatus = Literal[
    "known", "partial", "unknown", "conflicted", "stale"
]


@dataclass
class _SessionState:
    series_id: str
    session_key: str
    memberships: dict[str, set[str]] = field(default_factory=dict)
    historical_memberships: dict[str, set[str]] = field(default_factory=dict)
    collection_status: dict[str, _CollectionStatus] = field(default_factory=dict)
    membership_sources: dict[str, list[SourceRef]] = field(default_factory=dict)
    values: dict[str, ProvenancedValue] = field(default_factory=dict)
    value_history: dict[str, list[ProvenancedValue]] = field(default_factory=dict)
    uncertainties: dict[str, list[NormalizedEvent]] = field(default_factory=dict)
    diagnostics: list[ReconstructionDiagnostic] = field(default_factory=list)


def reduce_state(events: Iterable[NormalizedEvent]) -> StateReductionResult:
    """Reduce canonical events without comparing sequence values across sessions."""

    grouped: dict[tuple[str, str], list[NormalizedEvent]] = {}
    diagnostics: list[ReconstructionDiagnostic] = []
    for event in events:
        if event.session_status != "confirmed" or not event.session_key:
            diagnostics.append(
                _diagnostic(
                    event,
                    "unconfirmed_session_state_skipped",
                    "State evidence from an unknown or ambiguous session was not applied.",
                    "session",
                    event.session_key,
                )
            )
            continue
        grouped.setdefault((event.series_id, event.session_key), []).append(event)

    projections: list[StateProjection] = []
    for (series_id, session_key), session_events in sorted(grouped.items()):
        state = _SessionState(series_id=series_id, session_key=session_key)
        ordered = _ordered_session_events(session_events, state)
        unmatched_starts: dict[str, list[NormalizedEvent]] = {}
        reversed_starts: set[str] = set()
        previous_time = None

        for event in ordered:
            if previous_time is not None and event.occurred_at < previous_time:
                _mark_uncertain(
                    state,
                    "session",
                    event,
                    "session_timestamp_sequence_inversion",
                    "Timestamp order regressed within a confirmed session.",
                )
            previous_time = event.occurred_at

            if event.event_type == "series-started-game" and event.game_id:
                unmatched_starts.setdefault(event.game_id, []).append(event)

            if "!" in event.event_type:
                _apply_reversal(
                    state,
                    event,
                    unmatched_starts,
                    reversed_starts,
                )

            if event.state_patch_source in ("invalid", "ambiguous"):
                scope = _game_scope(event.game_id) if event.game_id else "session"
                _mark_uncertain(
                    state,
                    scope,
                    event,
                    "invalid_state_patch",
                    "State patch source or shape is invalid or ambiguous.",
                )
                continue

            patch = event.state_patch
            if patch is None:
                if event.payload.get("includes_full_state") is True:
                    _mark_uncertain(
                        state,
                        "session",
                        event,
                        "full_snapshot_state_unavailable",
                        "The event marked a full snapshot but has no usable state patch.",
                    )
                continue
            if event.attribution_status == "conflicted":
                scope = _game_scope(event.game_id) if event.game_id else "session"
                _mark_uncertain(
                    state,
                    scope,
                    event,
                    "conflicted_state_attribution",
                    "Conflicted source attribution prevents applying this state patch.",
                    status="conflicted",
                )
                continue

            if event.payload.get("includes_full_state") is True and not patch.full_snapshot:
                _mark_uncertain(
                    state,
                    "session",
                    event,
                    "full_snapshot_state_unavailable",
                    "The event marked a full snapshot but its usable seriesState is unavailable.",
                )

            _apply_patch(state, patch, event)

        diagnostics.extend(state.diagnostics)
        projections.append(_freeze_state(state))

    return StateReductionResult(
        sessions=tuple(projections),
        diagnostics=tuple(diagnostics),
    )


def _ordered_session_events(
    events: list[NormalizedEvent],
    state: _SessionState,
) -> list[NormalizedEvent]:
    valid: list[NormalizedEvent] = []
    for event in events:
        if event.sequence_number is None or event.event_index is None:
            _mark_uncertain(
                state,
                "session",
                event,
                "missing_session_order",
                "An event without session-local sequence and event index was not applied.",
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


def _apply_patch(
    state: _SessionState,
    patch: SeriesStatePatch,
    event: NormalizedEvent,
) -> None:
    full = patch.full_snapshot and patch.patch_source == "series_state"
    source = event.source
    series_fields = ("series_id", "started", "finished", "valid", "format")
    _apply_scalar_fields(
        state,
        patch,
        "series",
        series_fields,
        source,
        "series",
        full,
    )

    for incomplete_path in patch.incomplete_scopes:
        _mark_uncertain(
            state,
            incomplete_path,
            event,
            "incomplete_state_collection",
            "Malformed collection members make this state scope incomplete.",
        )
    if "series" in patch.incomplete_scopes:
        return

    if "games" not in patch.model_fields_set:
        if full:
            _mark_uncertain(
                state,
                "games",
                event,
                "missing_full_snapshot_collection",
                "A full snapshot omitted the games collection; prior membership was retained.",
            )
        return
    if patch.games is None:
        _mark_uncertain(
            state,
            "games",
            event,
            "invalid_state_collection",
            "The games collection is null rather than a validated collection.",
        )
        return

    game_ids = {game.game_id for game in patch.games}
    _update_membership(
        state,
        "games",
        game_ids,
        event,
        full=full,
        incomplete=_scope_incomplete("games", patch.incomplete_scopes),
    )
    for game in patch.games:
        _apply_game(state, game, event, full, patch.incomplete_scopes)

    if full and _full_tree_complete(patch):
        for uncertain_path in tuple(state.uncertainties):
            if (
                uncertain_path in {"session", "series", "games"}
                or uncertain_path.startswith("games/")
            ):
                state.uncertainties.pop(uncertain_path, None)
                state.collection_status[uncertain_path] = "known"


def _apply_game(
    state: _SessionState,
    game: GameStatePatch,
    event: NormalizedEvent,
    full: bool,
    incomplete_scopes: tuple[str, ...],
) -> None:
    game_path = f"games/{game.game_id}"
    if game_path in incomplete_scopes:
        return
    _apply_scalar_fields(
        state,
        game,
        game_path,
        ("map_name", "map_bounds", "clock"),
        event.source,
        "game",
        full,
    )
    collection_path = f"{game_path}/teams"
    if "teams" not in game.model_fields_set:
        if full:
            _mark_uncertain(
                state,
                collection_path,
                event,
                "missing_full_snapshot_collection",
                "A full game snapshot omitted teams; prior membership was retained.",
            )
        return
    if game.teams is None:
        _mark_uncertain(
            state,
            collection_path,
            event,
            "invalid_state_collection",
            "The teams collection is null rather than a validated collection.",
        )
        return
    team_ids = {team.team_id for team in game.teams}
    _update_membership(
        state,
        collection_path,
        team_ids,
        event,
        full=full,
        incomplete=_scope_incomplete(collection_path, incomplete_scopes),
    )
    for team in game.teams:
        _apply_team(state, game.game_id, team, event, full, incomplete_scopes)


def _apply_team(
    state: _SessionState,
    game_id: str,
    team: TeamStatePatch,
    event: NormalizedEvent,
    full: bool,
    incomplete_scopes: tuple[str, ...],
) -> None:
    team_path = f"games/{game_id}/teams/{team.team_id}"
    if team_path in incomplete_scopes:
        return
    _apply_scalar_fields(
        state,
        team,
        team_path,
        ("name", "side", "score", "won", "kills", "money"),
        event.source,
        "team",
        full,
    )
    collection_path = f"{team_path}/players"
    if "players" not in team.model_fields_set:
        if full:
            _mark_uncertain(
                state,
                collection_path,
                event,
                "missing_full_snapshot_collection",
                "A full team snapshot omitted players; prior membership was retained.",
            )
        return
    if team.players is None:
        _mark_uncertain(
            state,
            collection_path,
            event,
            "invalid_state_collection",
            "The players collection is null rather than a validated collection.",
        )
        return
    player_ids = {player.player_id for player in team.players}
    _update_membership(
        state,
        collection_path,
        player_ids,
        event,
        full=full,
        incomplete=_scope_incomplete(collection_path, incomplete_scopes),
    )
    for player in team.players:
        _apply_player(
            state,
            game_id,
            team.team_id,
            player,
            event,
            full,
            incomplete_scopes,
        )


def _apply_player(
    state: _SessionState,
    game_id: str,
    team_id: str,
    player: PlayerStatePatch,
    event: NormalizedEvent,
    full: bool,
    incomplete_scopes: tuple[str, ...],
) -> None:
    player_path = f"games/{game_id}/teams/{team_id}/players/{player.player_id}"
    if player_path in incomplete_scopes:
        return
    fields = (
        ("name", "character", "kills", "deaths", "alive", "current_health")
        if f"{player_path}/position" in incomplete_scopes
        else (
            "name",
            "character",
            "kills",
            "deaths",
            "alive",
            "current_health",
            "position",
        )
    )
    _apply_scalar_fields(
        state,
        player,
        player_path,
        fields,
        event.source,
        "player",
        full,
    )


def _apply_scalar_fields(
    state: _SessionState,
    patch: object,
    entity_path: str,
    field_names: tuple[str, ...],
    source: SourceRef,
    scope: _Scope,
    full: bool,
) -> None:
    fields_set = patch.model_fields_set
    for field_name in field_names:
        path = f"{entity_path}/{field_name}"
        if field_name in fields_set:
            _set_value(
                state,
                path,
                getattr(patch, field_name),
                "known",
                source,
                scope,
            )
        elif full:
            _set_value(state, path, None, "unknown", source, scope)


def _set_value(
    state: _SessionState,
    path: str,
    value: object,
    status: _ValueStatus,
    source: SourceRef,
    scope: _Scope,
) -> None:
    previous = state.values.get(path)
    if previous is not None:
        state.value_history.setdefault(path, []).append(previous)
    provenance = Provenance(
        field_path=path,
        scope=scope,
        source=source,
        status=status,
        message=None if status == "known" else "Not asserted by this snapshot.",
    )
    state.values[path] = ProvenancedValue(
        status=status,
        value=value,
        provenance=(provenance,),
    )


def _update_membership(
    state: _SessionState,
    path: str,
    present_ids: set[str],
    event: NormalizedEvent,
    *,
    full: bool,
    incomplete: bool,
) -> None:
    old_ids = state.memberships.get(path, set())
    state.historical_memberships.setdefault(path, set()).update(present_ids)
    if incomplete:
        state.memberships[path] = old_ids | present_ids
        state.collection_status[path] = "stale"
        _remember_membership_source(state, path, event)
        return
    if full:
        state.memberships[path] = set(present_ids)
        state.collection_status[path] = "known"
        _clear_uncertainty(state, path, event)
    else:
        state.memberships[path] = old_ids | present_ids
        state.collection_status[path] = "partial"
    _remember_membership_source(state, path, event)


def _remember_membership_source(
    state: _SessionState,
    path: str,
    event: NormalizedEvent,
) -> None:
    sources = state.membership_sources.setdefault(path, [])
    if not sources or sources[-1] != event.source:
        sources.append(event.source)


def _apply_reversal(
    state: _SessionState,
    reversal: NormalizedEvent,
    unmatched_starts: dict[str, list[NormalizedEvent]],
    reversed_starts: set[str],
) -> None:
    if reversal.event_type != "series-!started-game":
        scope = _game_scope(reversal.game_id) if reversal.game_id else "session"
        _mark_uncertain(
            state,
            scope,
            reversal,
            "unsupported_reversal",
            "This reversal type has no approved state inverse.",
        )
        return

    if reversal.game_id is None:
        _mark_uncertain(
            state,
            "session",
            reversal,
            "unresolved_game_start_reversal",
            "The game-start reversal has no explicit game identity.",
        )
        return

    candidates = [
        start
        for start in unmatched_starts.get(reversal.game_id, ())
        if start.event_id not in reversed_starts
        and (
            reversal.reversal_of_event_id is None
            or reversal.reversal_of_event_id == start.event_id
        )
    ]
    if len(candidates) != 1:
        _mark_uncertain(
            state,
            _game_scope(reversal.game_id),
            reversal,
            "unresolved_game_start_reversal",
            "The game-start reversal did not identify exactly one preceding start.",
        )
        return

    start = candidates[0]
    reversed_starts.add(start.event_id)
    current = state.memberships.get("games")
    if current is not None:
        current.discard(reversal.game_id)
        _remember_membership_source(state, "games", reversal)
        state.collection_status["games"] = "known"
    state.collection_status[_game_scope(reversal.game_id)] = "known"
    state.diagnostics.append(
        _diagnostic(
            reversal,
            "game_start_rolled_back",
            "A uniquely matched game start was rolled back; historical event evidence remains.",
            "game",
            reversal.game_id,
            related_event_ids=(start.event_id,),
            severity="info",
        )
    )


def _mark_uncertain(
    state: _SessionState,
    scope_path: str,
    event: NormalizedEvent,
    code: str,
    message: str,
    *,
    severity: Literal["info", "warning", "error"] = "warning",
    status: Literal["stale", "conflicted"] = "stale",
) -> None:
    state.uncertainties.setdefault(scope_path, []).append(event)
    state.collection_status[scope_path] = "stale"
    for path, value in tuple(state.values.items()):
        if path == scope_path or path.startswith(scope_path.rstrip("/") + "/"):
            provenance = tuple(
                Provenance(
                    field_path=item.field_path,
                    scope=item.scope,
                    source=item.source,
                    status=status,
                    message=message,
                )
                for item in value.provenance
            ) + (
                Provenance(
                    field_path=path,
                    scope=_scope_for_path(path),
                    source=event.source,
                    status=status,
                    message=message,
                ),
            )
            state.value_history.setdefault(path, []).append(value)
            state.values[path] = ProvenancedValue(
                status=status,
                value=value.value,
                provenance=provenance,
            )
    state.diagnostics.append(
        _diagnostic(
            event,
            code,
            message,
            _diagnostic_scope(scope_path),
            scope_path,
            severity=severity,
        )
    )


def _clear_uncertainty(
    state: _SessionState,
    covered_path: str,
    event: NormalizedEvent,
) -> None:
    if covered_path == "session":
        if not _full_snapshot_available(state, event):
            return
        state.uncertainties.pop("session", None)
        state.collection_status["session"] = "known"
        return
    for uncertain_path in tuple(state.uncertainties):
        if uncertain_path == covered_path:
            state.uncertainties.pop(uncertain_path, None)
            state.collection_status[uncertain_path] = "known"


def _full_snapshot_available(
    state: _SessionState,
    event: NormalizedEvent,
) -> bool:
    patch = event.state_patch
    if (
        patch is None
        or not patch.full_snapshot
        or bool(patch.incomplete_scopes)
        or "games" not in patch.model_fields_set
        or patch.games is None
        or _scope_incomplete("games", patch.incomplete_scopes)
    ):
        return False
    for game in patch.games:
        if "teams" not in game.model_fields_set or game.teams is None:
            return False
        game_path = f"games/{game.game_id}/teams"
        if _scope_incomplete(game_path, patch.incomplete_scopes):
            return False
        for team in game.teams:
            if "players" not in team.model_fields_set or team.players is None:
                return False
            players_path = (
                f"games/{game.game_id}/teams/{team.team_id}/players"
            )
            if _scope_incomplete(players_path, patch.incomplete_scopes):
                return False
    return True


def _full_tree_complete(patch: SeriesStatePatch) -> bool:
    if (
        not patch.full_snapshot
        or bool(patch.incomplete_scopes)
        or "games" not in patch.model_fields_set
        or patch.games is None
        or _scope_incomplete("games", patch.incomplete_scopes)
    ):
        return False
    for game in patch.games:
        if (
            "teams" not in game.model_fields_set
            or game.teams is None
            or _scope_incomplete(
                f"games/{game.game_id}/teams",
                patch.incomplete_scopes,
            )
        ):
            return False
        for team in game.teams:
            if (
                "players" not in team.model_fields_set
                or team.players is None
                or _scope_incomplete(
                    f"games/{game.game_id}/teams/{team.team_id}/players",
                    patch.incomplete_scopes,
                )
            ):
                return False
    return True


def _scope_incomplete(path: str, incomplete_scopes: tuple[str, ...]) -> bool:
    return path in incomplete_scopes


def _game_scope(game_id: str) -> str:
    return f"games/{game_id}"


def _scope_for_path(path: str) -> _Scope:
    if path == "series" or path.startswith("series/"):
        return "series"
    if "/players/" in path:
        return "player"
    if "/teams/" in path:
        return "team"
    return "game"


def _diagnostic_scope(
    path: str,
) -> Literal["series", "session", "game", "round", "player", "position", "timeline"]:
    if path == "session":
        return "session"
    if path.startswith("games/") and "/players/" in path:
        return "player"
    if path.startswith("games/"):
        return "game"
    return "series"


def _diagnostic(
    event: NormalizedEvent,
    code: str,
    message: str,
    scope: Literal[
        "series", "session", "game", "round", "player", "position", "timeline"
    ],
    scope_id: str | None,
    *,
    related_event_ids: tuple[str, ...] = (),
    severity: Literal["info", "warning", "error"] = "warning",
) -> ReconstructionDiagnostic:
    return ReconstructionDiagnostic(
        code=code,
        severity=severity,
        scope=scope,
        scope_id=scope_id,
        source_event_ids=(event.event_id, *related_event_ids),
        message=message,
    )


def _freeze_state(state: _SessionState) -> StateProjection:
    trusted = not state.uncertainties and all(
        status not in ("stale", "conflicted")
        for status in state.collection_status.values()
    )
    return StateProjection(
        series_id=state.series_id,
        session_key=state.session_key,
        memberships={
            path: tuple(sorted(entity_ids))
            for path, entity_ids in sorted(state.memberships.items())
        },
        historical_memberships={
            path: tuple(sorted(entity_ids))
            for path, entity_ids in sorted(state.historical_memberships.items())
        },
        collection_status=dict(sorted(state.collection_status.items())),
        membership_sources={
            path: tuple(sources)
            for path, sources in sorted(state.membership_sources.items())
        },
        values=dict(sorted(state.values.items())),
        value_history={
            path: tuple(history)
            for path, history in sorted(state.value_history.items())
        },
        trusted=trusted,
        diagnostics=tuple(state.diagnostics),
    )
