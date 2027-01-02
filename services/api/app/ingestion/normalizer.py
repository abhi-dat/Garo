"""Normalize documented GRID event variants into canonical event records."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from app.domain.models import (
    EntityRef,
    NormalizedEvent,
    SeriesStatePatch,
    SourceRef,
)
from pydantic import ValidationError

from .grid_reader import EnvelopeRecord
from .session_tracker import SessionContext


@dataclass(frozen=True)
class NormalizationDiagnostic:
    """A bounded normalization issue without a raw payload."""

    code: str
    message: str
    event_id: str | None = None


@dataclass(frozen=True)
class NormalizationOutcome:
    """Canonical event or an explicit non-event result."""

    event: NormalizedEvent | None
    diagnostics: tuple[NormalizationDiagnostic, ...] = ()


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _entity(value: object) -> EntityRef | None:
    if not isinstance(value, Mapping):
        return None
    entity_type = _text(value.get("type"))
    if entity_type is None:
        return None
    source_id = _text(value.get("id"))
    return EntityRef(entity_type=entity_type, source_id=source_id)


def _player_patch(raw: Mapping[str, object]) -> dict[str, object] | None:
    player_id = _text(raw.get("id") or raw.get("player_id"))
    if player_id is None:
        return None
    patch: dict[str, object] = {"player_id": player_id}
    for source, target in (
        ("name", "name"),
        ("character", "character"),
        ("kills", "kills"),
        ("deaths", "deaths"),
        ("alive", "alive"),
        ("currentHealth", "current_health"),
        ("current_health", "current_health"),
    ):
        if source in raw:
            patch[target] = raw[source]
    if "position" in raw:
        position = raw["position"]
        if isinstance(position, Mapping):
            patch["position"] = dict(position)
    return patch


def _team_patch(raw: Mapping[str, object]) -> dict[str, object] | None:
    team_id = _text(raw.get("id") or raw.get("team_id"))
    if team_id is None:
        return None
    patch: dict[str, object] = {"team_id": team_id}
    for source, target in (
        ("name", "name"),
        ("side", "side"),
        ("score", "score"),
        ("won", "won"),
        ("kills", "kills"),
        ("money", "money"),
    ):
        if source in raw:
            patch[target] = raw[source]
    players = raw.get("players")
    if isinstance(players, list):
        parsed_players = []
        for player in players:
            if isinstance(player, Mapping):
                parsed = _player_patch(player)
                if parsed is not None:
                    parsed_players.append(parsed)
        patch["players"] = parsed_players
    return patch


def _game_patch(raw: Mapping[str, object]) -> dict[str, object] | None:
    game_id = _text(raw.get("id") or raw.get("game_id") or raw.get("gameId"))
    if game_id is None:
        return None
    patch: dict[str, object] = {"game_id": game_id}
    map_value = raw.get("map")
    if isinstance(map_value, Mapping):
        map_name = _text(map_value.get("name") or map_value.get("map_name"))
        if map_name is not None:
            patch["map_name"] = map_name
        bounds = map_value.get("bounds")
        if isinstance(bounds, Mapping):
            patch["map_bounds"] = dict(bounds)
    if "clock" in raw and isinstance(raw["clock"], Mapping):
        patch["clock"] = dict(raw["clock"])
    teams = raw.get("teams")
    if isinstance(teams, list):
        parsed_teams = []
        for team in teams:
            if isinstance(team, Mapping):
                parsed = _team_patch(team)
                if parsed is not None:
                    parsed_teams.append(parsed)
        patch["teams"] = parsed_teams
    return patch


def _series_state_patch(
    event: Mapping[str, object],
) -> tuple[SeriesStatePatch | None, tuple[NormalizationDiagnostic, ...]]:
    state_value = event.get("seriesState")
    delta_value = event.get("seriesStateDelta")
    if not isinstance(state_value, Mapping) and not isinstance(delta_value, Mapping):
        if "seriesState" in event and event["seriesState"] is not None:
            return None, (
                NormalizationDiagnostic(
                    "invalid_series_state",
                    "seriesState was present but was not an object.",
                ),
            )
        if "seriesStateDelta" in event and event["seriesStateDelta"] is not None:
            return None, (
                NormalizationDiagnostic(
                    "invalid_series_state_delta",
                    "seriesStateDelta was present but was not an object.",
                ),
            )
        return None, ()

    raw_state = state_value if isinstance(state_value, Mapping) else delta_value
    if not isinstance(raw_state, Mapping):
        return None, ()

    patch_values: dict[str, object] = {}
    for source, target in (
        ("id", "series_id"),
        ("started", "started"),
        ("finished", "finished"),
        ("valid", "valid"),
    ):
        if source in raw_state:
            patch_values[target] = raw_state[source]
    if "format" in raw_state and isinstance(raw_state["format"], Mapping):
        patch_values["format"] = dict(raw_state["format"])

    diagnostics: list[NormalizationDiagnostic] = []
    games = raw_state.get("games")
    if isinstance(games, list):
        parsed_games: list[dict[str, object]] = []
        for game in games:
            if isinstance(game, Mapping):
                parsed = _game_patch(game)
                if parsed is not None:
                    parsed_games.append(parsed)
                else:
                    diagnostics.append(
                        NormalizationDiagnostic(
                            "state_game_missing_id",
                            "A represented series-state game has no explicit ID.",
                        )
                    )
        patch_values["games"] = parsed_games
    elif "games" in raw_state:
        diagnostics.append(
            NormalizationDiagnostic(
                "invalid_state_games",
                "series-state games member was not an array.",
            )
        )

    full_snapshot = (
        isinstance(state_value, Mapping)
        and event.get("includesFullState") is True
    )
    patch_values["full_snapshot"] = full_snapshot
    try:
        return SeriesStatePatch.model_validate(patch_values), tuple(diagnostics)
    except ValidationError:
        return None, tuple(
            diagnostics
            + [
                NormalizationDiagnostic(
                    "invalid_state_patch",
                    "series-state patch could not be validated.",
                )
            ]
        )


def _explicit_attribution(
    event: Mapping[str, object],
    state_patch: SeriesStatePatch | None,
) -> tuple[str | None, str | None, str]:
    direct_game = _text(event.get("game_id") or event.get("gameId"))
    actor = event.get("actor")
    target = event.get("target")

    game_id = direct_game
    round_id: str | None = None
    candidates: set[str] = set()
    if game_id:
        candidates.add(game_id)

    for entity in (actor, target):
        if not isinstance(entity, Mapping):
            continue
        entity_type = _text(entity.get("type"))
        entity_id = _text(entity.get("id"))
        if entity_type == "game" and entity_id:
            candidates.add(entity_id)
            game_id = entity_id
        if entity_type == "round" and entity_id:
            round_id = entity_id

    if len(candidates) > 1:
        return None, round_id, "conflicted"
    if candidates:
        return next(iter(candidates)), round_id, "explicit"
    if round_id:
        return None, round_id, "explicit"

    if isinstance(state_patch, SeriesStatePatch) and state_patch.games:
        state_games = {
            game.game_id
            for game in state_patch.games
            if game.game_id
        }
        if len(state_games) == 1:
            return next(iter(state_games)), None, "explicit"
        if len(state_games) > 1:
            return None, None, "conflicted"
    return None, None, "unassigned"


def _explicit_reversal(
    event: Mapping[str, object],
) -> tuple[str | None, str]:
    if "!" not in str(event.get("type") or ""):
        return None, "not_reversal"
    for key in (
        "reversalOfEventId",
        "reversal_of_event_id",
        "reversedEventId",
        "reversed_event_id",
        "originalEventId",
        "targetEventId",
    ):
        target_id = _text(event.get(key))
        if target_id:
            return target_id, "supported"

    target = event.get("target")
    if isinstance(target, Mapping):
        target_id = _text(target.get("event_id") or target.get("eventId"))
        if target_id:
            return target_id, "supported"
    return None, "ambiguous"


def normalize_event(
    envelope: EnvelopeRecord,
    event: Mapping[str, object],
    event_index: int,
    session: SessionContext,
    fallback_series_id: str,
) -> NormalizationOutcome:
    """Convert one source event to NormalizedEvent without applying state inverses."""

    diagnostics: list[NormalizationDiagnostic] = []
    event_id = _text(event.get("id"))
    if event_id is None:
        return NormalizationOutcome(
            event=None,
            diagnostics=(NormalizationDiagnostic(
                "missing_event_id",
                "Event has no explicit source event ID.",
            ),),
        )
    event_type = _text(event.get("type"))
    if event_type is None:
        diagnostics.append(
            NormalizationDiagnostic(
                "missing_event_type",
                "Event has no valid event type.",
                event_id,
            )
        )
        event_type = "unsupported"
    elif not _supported_type_shape(event_type):
        diagnostics.append(
            NormalizationDiagnostic(
                "unsupported_event_variant",
                "Event type does not match the documented actor-action-target shape.",
                event_id,
            )
        )

    if envelope.occurred_at is None:
        return NormalizationOutcome(
            event=None,
            diagnostics=tuple(
                diagnostics
                + [NormalizationDiagnostic(
                    "missing_event_timestamp",
                    "Source envelope timestamp is missing or invalid.",
                    event_id,
                )]
            ),
        )

    state_patch, state_diagnostics = _series_state_patch(event)
    diagnostics.extend(state_diagnostics)
    game_id, round_id, attribution_status = _explicit_attribution(
        event, state_patch
    )
    reversed_event_id, reversal_status = _explicit_reversal(event)

    actor = _entity(event.get("actor"))
    target = _entity(event.get("target"))
    action = _text(event.get("action"))
    series_id = _text(envelope.series_id) or fallback_series_id

    payload: dict[str, object] = {}
    if action is not None:
        payload["action"] = action
    if "includesFullState" in event:
        payload["includes_full_state"] = event["includesFullState"]
    for key in ("actorStatePresent", "targetStatePresent"):
        if key in event:
            payload[key] = event[key]
    if isinstance(event.get("actor"), Mapping) and "state" in event["actor"]:
        payload["actor_state_present"] = True
    if isinstance(event.get("actor"), Mapping) and "stateDelta" in event["actor"]:
        payload["actor_state_delta_present"] = True
    if isinstance(event.get("target"), Mapping) and "state" in event["target"]:
        payload["target_state_present"] = True
    if isinstance(event.get("target"), Mapping) and "stateDelta" in event["target"]:
        payload["target_state_delta_present"] = True
    if event_type == "unsupported":
        payload["normalized_variant"] = "unsupported"

    source = SourceRef(
        event_id=event_id,
        envelope_id=envelope.envelope_id,
        series_id=series_id,
        session_key=session.session_key,
        session_ordinal=session.session_ordinal,
        sequence_number=envelope.sequence_number,
        event_index=event_index,
        occurred_at=envelope.occurred_at,
    )
    normalized = NormalizedEvent(
        event_id=event_id,
        event_type=event_type,
        occurred_at=envelope.occurred_at,
        series_id=series_id,
        session_key=session.session_key,
        session_ordinal=session.session_ordinal,
        session_status=session.status,
        sequence_number=envelope.sequence_number,
        event_index=event_index,
        actor=actor,
        action=action,
        target=target,
        game_id=game_id,
        round_id=round_id,
        attribution_status=attribution_status,
        payload=payload,
        state_patch=state_patch,
        source=source,
        reversal_of_event_id=reversed_event_id,
        reversal_status=reversal_status,
    )
    return NormalizationOutcome(normalized, tuple(diagnostics))


def _supported_type_shape(event_type: str) -> bool:
    parts = event_type.split("-")
    return len(parts) >= 3 and all(part for part in parts)
