"""Read-only, aggregate audit of GRID player positions and ability supplements."""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import re
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

try:
    import zstandard as _zstandard
except ImportError:
    _zstandard = None

try:
    from compression import zstd as _stdlib_zstd
except ImportError:
    _stdlib_zstd = None

_ZSTD_ERRORS = tuple(
    error
    for module in (_zstandard, _stdlib_zstd)
    if module is not None
    if isinstance((error := getattr(module, "ZstdError", None)), type)
)

DEFAULT_SERIES_ID = "2877141"
DEFAULT_GAME_ID = "eba613ae-7e1b-410a-bddb-bda4c7a42c8e"
_MISSING = object()
_EVENT_TYPE_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9_.!:-]{0,99}\Z")
_MAX_POSITION_COMPARISON_GAP_SECONDS = 5.0
_QUALITY_VALUES = (
    "ok",
    "gap_exceeded",
    "missing_after",
    "missing_before",
    "missing_both",
)


class AuditError(Exception):
    """Raised when required local GRID metadata or files are invalid."""


@dataclass
class PositionStats:
    """Aggregate selected-game position fields, keys, and state observations."""

    fields_by_source: Counter[str] = field(default_factory=Counter)
    valid_by_source: Counter[str] = field(default_factory=Counter)
    keyed_fields_by_source: Counter[str] = field(default_factory=Counter)
    series_fields_by_source: Counter[str] = field(default_factory=Counter)
    missing_values: int = 0
    invalid_values: int = 0
    full_snapshot_missing_fields: int = 0
    positions_without_player_id: int = 0
    positions_without_timestamp: int = 0
    unattributed_fields: int = 0
    inactive_game_state_position_fields: int = 0
    inactive_game_state_valid_positions: int = 0
    selected_players: set[str] = field(default_factory=set)
    source_unique_keys: dict[str, set[tuple[str, float]]] = field(
        default_factory=lambda: defaultdict(set)
    )
    source_coordinates_by_key: dict[
        tuple[str, float], dict[str, tuple[float, float]]
    ] = field(default_factory=dict)
    source_coordinate_conflicts: set[tuple[tuple[str, float], str]] = field(
        default_factory=set
    )
    observations: dict[tuple[str, float], PositionObservation] = field(
        default_factory=dict
    )
    structure_warnings: Counter[str] = field(default_factory=Counter)
    full_states: int = 0
    partial_states: int = 0
    unclassified_states: int = 0
    bounds_present: int = 0
    bounds_missing: int = 0
    bounds_unrecognized: int = 0
    bounds_ranges: set[tuple[float, float, float, float]] = field(
        default_factory=set
    )


@dataclass
class PositionObservation:
    """Merged state-position values and lifecycle context for one player/timestamp."""

    coordinates: tuple[float, float] | None
    game_id: str | None
    round_id: str | None
    sources: set[str] = field(default_factory=set)
    coordinate_conflict: bool = False
    game_conflict: bool = False
    round_conflict: bool = False


@dataclass
class SelectedGameMetadata:
    """Selected-game metadata needed to qualify round coverage."""

    map_name: str
    finished_values: set[str] = field(default_factory=set)
    session_validity: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class GapInterval:
    """A positive timestamp interval with game/round classification."""

    player_id: str
    seconds: float
    category: str
    start_game_id: str | None
    end_game_id: str | None
    start_round_id: str | None
    end_round_id: str | None


@dataclass
class CoordinateChangeStats:
    """Aggregate comparisons of consecutive, context-valid state positions."""

    totals: Counter[str] = field(default_factory=Counter)
    by_player: dict[str, Counter[str]] = field(default_factory=lambda: defaultdict(Counter))
    by_round: dict[str, Counter[str]] = field(default_factory=lambda: defaultdict(Counter))


@dataclass
class AbilityStats:
    """Aggregate selected-series supplement counts and join outcomes."""

    total_records: int = 0
    malformed_json: int = 0
    non_object_records: int = 0
    selected_game_records: int = 0
    other_game_records: int = 0
    missing_game_id: int = 0
    in_grid_true: int = 0
    in_grid_false: int = 0
    in_grid_unknown: int = 0
    records_with_grid_event_id: int = 0
    interpolated_positions: int = 0
    frame_before: int = 0
    frame_after: int = 0
    quality_counts: Counter[str] = field(default_factory=Counter)
    unknown_quality: int = 0
    missing_quality: int = 0
    supplement_join_ids: Counter[str] = field(default_factory=Counter)
    joined_records: int = 0
    unmatched_records: int = 0
    ambiguous_records: int = 0
    other_game_matches: int = 0
    game_consistency_unknown: int = 0
    player_matches: int = 0
    player_mismatches: int = 0
    player_consistency_unknown: int = 0
    series_id_mismatches: int = 0
    interpolated_xyz: int = 0
    interpolated_xy_only: int = 0


@dataclass
class AuditStats:
    """Aggregate feed metrics; no raw events or identifying records are retained."""

    envelopes: int = 0
    events: int = 0
    malformed_json: int = 0
    unexpected: Counter[str] = field(default_factory=Counter)
    feed_starts: int = 0
    feed_ends: int = 0
    active_game_id: str | None = None
    active_round_id: str | None = None
    lifecycle_conflicts: int = 0
    round_context_conflicts: int = 0
    round_start_markers_missing_id: int = 0
    round_end_markers_missing_id: int = 0
    round_inventory: dict[str, set[str]] = field(
        default_factory=lambda: defaultdict(set)
    )
    ended_rounds: set[tuple[str, str]] = field(default_factory=set)
    invalidated_rounds: set[tuple[str, str]] = field(default_factory=set)
    round_inventory_incomplete_games: set[str] = field(default_factory=set)
    ability_events: dict[str, list[tuple[str | None, str | None]]] = field(
        default_factory=lambda: defaultdict(list)
    )
    positions: PositionStats = field(default_factory=PositionStats)


def _norm(value: Any) -> str:
    """Normalize documented field names for tolerant lookup."""
    return "".join(char.lower() for char in str(value) if char.isalnum())


def _get(mapping: Mapping[str, Any], *names: str) -> Any:
    """Return a value by normalized key or the absent-field sentinel."""
    wanted = {_norm(name) for name in names}
    for key, value in mapping.items():
        if _norm(key) in wanted:
            return value
    return _MISSING


def _text(value: Any) -> str | None:
    """Convert a scalar value to trimmed text."""
    if value is _MISSING or value is None or isinstance(value, (Mapping, list)):
        return None
    result = str(value).strip()
    return result or None


def _csv_rows(path: Path, label: str) -> Iterable[dict[str, str]]:
    """Yield rows from a required CSV without loading the complete table."""
    if not path.is_file():
        raise AuditError(f"Required metadata file is missing: {label}")
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as source:
            reader = csv.DictReader(source)
            if not reader.fieldnames:
                raise AuditError(f"Metadata file has no header: {label}")
            yield from reader
    except (OSError, UnicodeError, csv.Error) as error:
        raise AuditError(f"Could not read metadata file: {label}") from error


def _series_row(path: Path, series_id: str) -> dict[str, str]:
    """Find the selected series and its documented feed/supplement paths."""
    for row in _csv_rows(path, "val/series.csv"):
        if _text(_get(row, "series_id")) == series_id:
            return row
    raise AuditError("Selected series was not found in val/series.csv")


def _selected_game_metadata(
    path: Path, series_id: str, game_id: str
) -> SelectedGameMetadata:
    """Find selected map and completion/session metadata without player data."""
    names: set[str] = set()
    finished_values: set[str] = set()
    session_validity: set[str] = set()
    for row in _csv_rows(path, "meta/games.csv"):
        if (
            _text(_get(row, "title")) not in (None, "val")
            or _text(_get(row, "series_id")) != series_id
            or _text(_get(row, "game_id")) != game_id
        ):
            continue
        map_name = _text(_get(row, "map", "map_name"))
        if map_name:
            names.add(map_name)
        finished = _text(_get(row, "finished"))
        if finished:
            finished_values.add(finished.lower())
        session_valid = _text(_get(row, "session_valid"))
        if session_valid:
            session_validity.add(session_valid.lower())
    if not names:
        raise AuditError("Selected game was not found in meta/games.csv")
    return SelectedGameMetadata(
        map_name=", ".join(sorted(names)),
        finished_values=finished_values,
        session_validity=session_validity,
    )


def _local_zst_path(
    data_root: Path, row: Mapping[str, Any], field_name: str, label: str
) -> Path | None:
    """Resolve a catalog path, rejecting paths outside the local data root."""
    relative = _text(_get(row, field_name))
    if not relative:
        return None
    root = data_root.resolve()
    candidate = Path(relative)
    resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if root not in resolved.parents or resolved.suffix.lower() != ".zst":
        raise AuditError(f"{label} path is not a local .zst file under --data-dir")
    return resolved


def _iter_zstd_lines(path: Path) -> Iterable[bytes]:
    """Yield decompressed JSONL lines from a streaming Zstandard reader."""
    if _zstandard is not None:
        with path.open("rb") as source:
            reader = _zstandard.ZstdDecompressor().stream_reader(
                source, read_across_frames=True
            )
            with reader:
                with io.BufferedReader(reader) as lines:
                    yield from lines
    elif _stdlib_zstd is not None:
        with _stdlib_zstd.open(path, "rb") as lines:
            yield from lines
    else:
        raise AuditError(
            "Zstandard support is unavailable; install the declared zstandard dependency"
        )


def _timestamp(value: Any) -> float | None:
    """Parse documented UTC ISO timestamps into comparable epoch seconds."""
    text = _text(value)
    if text is None:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    seconds = parsed.timestamp()
    return seconds if math.isfinite(seconds) else None


def _number(value: Any) -> float | None:
    """Accept only finite JSON numbers, rejecting booleans and numeric strings."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _xy(value: Any) -> tuple[float, float] | None:
    """Validate a documented two-dimensional position payload."""
    if not isinstance(value, Mapping):
        return None
    x = _number(_get(value, "x"))
    y = _number(_get(value, "y"))
    return (x, y) if x is not None and y is not None else None


def _xyz(value: Any) -> tuple[float, float, float] | None:
    """Validate a supplement three-dimensional interpolated position."""
    if not isinstance(value, Mapping):
        return None
    x = _number(_get(value, "x"))
    y = _number(_get(value, "y"))
    z = _number(_get(value, "z"))
    return (x, y, z) if x is not None and y is not None and z is not None else None


def _bound_range(bounds: Any) -> tuple[float, float, float, float] | None:
    """Read only explicitly named finite x/y extrema from a bounds object."""
    if not isinstance(bounds, Mapping):
        return None

    def axis_range(axis: str) -> tuple[float, float] | None:
        lower = _number(_get(bounds, f"min{axis}", f"{axis}Min"))
        upper = _number(_get(bounds, f"max{axis}", f"{axis}Max"))
        axis_value = _get(bounds, axis)
        if isinstance(axis_value, Mapping):
            lower = lower if lower is not None else _number(_get(axis_value, "min"))
            upper = upper if upper is not None else _number(_get(axis_value, "max"))
        lower_bounds = _get(bounds, "min")
        upper_bounds = _get(bounds, "max")
        if isinstance(lower_bounds, Mapping) and isinstance(upper_bounds, Mapping):
            lower = lower if lower is not None else _number(_get(lower_bounds, axis))
            upper = upper if upper is not None else _number(_get(upper_bounds, axis))
        if lower is None or upper is None or upper <= lower:
            return None
        return lower, upper

    x_range = axis_range("x")
    y_range = axis_range("y")
    if x_range is None or y_range is None:
        return None
    return x_range[0], x_range[1], y_range[0], y_range[1]


def _game_id(mapping: Mapping[str, Any]) -> str | None:
    """Read an explicit game identifier from a documented game object."""
    return _text(_get(mapping, "id", "game_id", "gameId"))


def _event_type(event: Mapping[str, Any]) -> str | None:
    """Read an event type while rejecting arbitrary structured values."""
    value = _text(_get(event, "type"))
    return value if value and _EVENT_TYPE_PATTERN.fullmatch(value) else None


def _explicit_event_game(event: Mapping[str, Any]) -> str | None:
    """Extract only explicit game identity fields from an event."""
    direct = _text(_get(event, "game_id", "gameId"))
    if direct:
        return direct
    actor = _get(event, "actor")
    if isinstance(actor, Mapping) and _norm(_get(actor, "type")) == "game":
        actor_game_id = _text(_get(actor, "id"))
        if actor_game_id:
            return actor_game_id
    state = _get(event, "seriesState")
    if isinstance(state, Mapping):
        game = _get(state, "game")
        if isinstance(game, Mapping):
            return _game_id(game)
    return None


def _lifecycle(event: Mapping[str, Any]) -> tuple[str, str | None] | None:
    """Identify documented game start/end events and reversals."""
    operations = {
        "series-started-game": "start",
        "series-ended-game": "end",
        "series-!started-game": "reverse_start",
        "series-!ended-game": "reverse_end",
    }
    operation = operations.get(_event_type(event) or "")
    if operation is None:
        return None
    target = _get(event, "target")
    game_id = None
    if isinstance(target, Mapping) and _norm(_get(target, "type")) == "game":
        game_id = _text(_get(target, "id"))
    return operation, game_id


def _apply_lifecycle(
    transitions: list[tuple[str, str | None]], stats: AuditStats
) -> None:
    """Update active game context conservatively after one envelope."""
    if not transitions:
        return
    if len(transitions) != 1 or transitions[0][1] is None:
        stats.lifecycle_conflicts += 1
        stats.active_game_id = None
        stats.active_round_id = None
        return
    operation, game_id = transitions[0]
    if operation in ("start", "reverse_end"):
        if stats.active_game_id not in (None, game_id):
            stats.lifecycle_conflicts += 1
            stats.active_game_id = None
            stats.active_round_id = None
        else:
            stats.active_game_id = game_id
            stats.active_round_id = None
    elif operation in ("end", "reverse_start"):
        if stats.active_game_id not in (None, game_id):
            stats.lifecycle_conflicts += 1
        stats.active_game_id = None
        stats.active_round_id = None


def _round_lifecycle(event: Mapping[str, Any]) -> tuple[str, str | None] | None:
    """Identify round boundaries only from documented target-round events."""
    operations = {
        "game-started-round": "start",
        "game-ended-round": "end",
        "game-!started-round": "reverse_start",
        "game-!ended-round": "reverse_end",
    }
    operation = operations.get(_event_type(event) or "")
    if operation is None:
        return None
    target = _get(event, "target")
    round_id = None
    if isinstance(target, Mapping) and _norm(_get(target, "type")) == "round":
        round_id = _text(_get(target, "id"))
    return operation, round_id


def _apply_round_lifecycle(
    transitions: list[tuple[str, str | None, str | None]], stats: AuditStats
) -> None:
    """Update round context and explicit round inventory without inventing IDs."""
    if not transitions:
        return
    if len(transitions) != 1:
        stats.round_context_conflicts += 1
        stats.active_round_id = None
        for _, game_id, _ in transitions:
            if game_id:
                stats.round_inventory_incomplete_games.add(game_id)
        return

    operation, game_id, round_id = transitions[0]
    if game_id is None:
        stats.round_context_conflicts += 1
        stats.active_round_id = None
        return
    if round_id is None:
        stats.round_context_conflicts += 1
        stats.round_inventory_incomplete_games.add(game_id)
        if operation == "start":
            stats.round_start_markers_missing_id += 1
        elif operation == "end":
            stats.round_end_markers_missing_id += 1
        stats.active_round_id = None
        return

    key = (game_id, round_id)
    if operation == "start":
        if stats.active_game_id is None:
            stats.active_game_id = game_id
        elif stats.active_game_id != game_id:
            stats.round_context_conflicts += 1
            stats.round_inventory_incomplete_games.add(game_id)
            stats.active_round_id = None
            return
        if stats.active_round_id not in (None, round_id):
            stats.round_context_conflicts += 1
            stats.round_inventory_incomplete_games.add(game_id)
        stats.round_inventory[game_id].add(round_id)
        stats.ended_rounds.discard(key)
        stats.active_round_id = round_id
    elif operation == "end":
        if stats.active_game_id not in (None, game_id):
            stats.round_context_conflicts += 1
            stats.round_inventory_incomplete_games.add(game_id)
            stats.active_round_id = None
            return
        if round_id not in stats.round_inventory[game_id]:
            stats.round_inventory_incomplete_games.add(game_id)
        stats.round_inventory[game_id].add(round_id)
        if stats.active_round_id not in (None, round_id):
            stats.round_context_conflicts += 1
            stats.round_inventory_incomplete_games.add(game_id)
        stats.ended_rounds.add(key)
        stats.active_round_id = None
    elif operation == "reverse_start":
        if stats.active_game_id not in (None, game_id):
            stats.round_context_conflicts += 1
            stats.round_inventory_incomplete_games.add(game_id)
            stats.active_round_id = None
            return
        if round_id not in stats.round_inventory[game_id]:
            stats.round_inventory_incomplete_games.add(game_id)
        stats.round_inventory[game_id].discard(round_id)
        stats.ended_rounds.discard(key)
        stats.invalidated_rounds.add(key)
        stats.active_round_id = None
    elif operation == "reverse_end":
        if stats.active_game_id is None:
            stats.active_game_id = game_id
        elif stats.active_game_id != game_id:
            stats.round_context_conflicts += 1
            stats.round_inventory_incomplete_games.add(game_id)
            stats.active_round_id = None
            return
        if key not in stats.round_inventory[game_id]:
            stats.round_inventory_incomplete_games.add(game_id)
            stats.round_inventory[game_id].add(round_id)
        stats.ended_rounds.discard(key)
        stats.active_round_id = round_id


def _record_position(
    *,
    source: str,
    player_id: str | None,
    position: Any,
    field_present: bool,
    full_snapshot_missing: bool,
    game_id: str | None,
    round_id: str | None,
    timestamp: float | None,
    selected_game_id: str,
    stats: PositionStats,
) -> None:
    """Count one position field or complete-snapshot omission."""
    if not field_present:
        if full_snapshot_missing and game_id == selected_game_id:
            stats.full_snapshot_missing_fields += 1
        return
    stats.series_fields_by_source[source] += 1
    selected_game = game_id == selected_game_id
    if game_id is None:
        stats.unattributed_fields += 1
    if selected_game:
        stats.fields_by_source[source] += 1
    if position is None:
        if selected_game:
            stats.missing_values += 1
        return
    coordinates = _xy(position)
    if coordinates is None:
        if selected_game:
            stats.invalid_values += 1
        return

    if selected_game:
        stats.valid_by_source[source] += 1
    if player_id is None:
        if selected_game:
            stats.positions_without_player_id += 1
        return
    if selected_game:
        stats.selected_players.add(player_id)
    if timestamp is None:
        if selected_game:
            stats.positions_without_timestamp += 1
        return
    key = (player_id, timestamp)
    if selected_game:
        stats.keyed_fields_by_source[source] += 1
        stats.source_unique_keys[source].add(key)
        source_coordinates = stats.source_coordinates_by_key.setdefault(key, {})
        first_coordinates = source_coordinates.setdefault(source, coordinates)
        if first_coordinates != coordinates:
            stats.source_coordinate_conflicts.add((key, source))
    observation = stats.observations.get(key)
    if observation is None:
        stats.observations[key] = PositionObservation(
            coordinates=coordinates,
            game_id=game_id,
            round_id=round_id,
            sources={source},
        )
        return

    observation.sources.add(source)
    if observation.coordinate_conflict:
        pass
    elif observation.coordinates != coordinates:
        observation.coordinates = None
        observation.coordinate_conflict = True

    if observation.game_conflict:
        pass
    elif game_id is not None:
        if observation.game_id is None:
            observation.game_id = game_id
        elif observation.game_id != game_id:
            observation.game_id = None
            observation.game_conflict = True

    if observation.round_conflict:
        pass
    elif round_id is not None:
        if observation.round_id is None:
            observation.round_id = round_id
        elif observation.round_id != round_id:
            observation.round_id = None
            observation.round_conflict = True


def _record_bounds(
    bounds: Any, game_id: str | None, selected_game_id: str, stats: PositionStats
) -> None:
    """Aggregate selected-game bounds without retaining the source object."""
    if game_id != selected_game_id:
        return
    if bounds is _MISSING or bounds is None:
        stats.bounds_missing += 1
        return
    stats.bounds_present += 1
    parsed = _bound_range(bounds)
    if parsed is None:
        stats.bounds_unrecognized += 1
    else:
        stats.bounds_ranges.add(parsed)


def _extract_series_state(
    state: Any,
    *,
    source: str,
    is_full_snapshot: bool,
    fallback_game_id: str | None,
    fallback_round_id: str | None,
    timestamp: float | None,
    selected_game_id: str,
    stats: PositionStats,
) -> None:
    """Inspect only documented games/teams/players state structures."""
    if not isinstance(state, Mapping):
        stats.structure_warnings[f"{source}_not_object"] += 1
        return
    games = _get(state, "games")
    if games is _MISSING or games is None:
        if is_full_snapshot:
            stats.structure_warnings[f"{source}_full_snapshot_games_missing"] += 1
        return
    if not isinstance(games, list):
        stats.structure_warnings[f"{source}_games_invalid"] += 1
        return
    for game in games:
        if not isinstance(game, Mapping):
            stats.structure_warnings[f"{source}_non_object_game"] += 1
            continue
        explicit_game_id = _game_id(game)
        active_state = fallback_game_id is not None and (
            explicit_game_id is None or explicit_game_id == fallback_game_id
        )
        current_game_id = explicit_game_id or fallback_game_id
        if source == "seriesState" and active_state:
            map_value = _get(game, "map")
            bounds = _get(map_value, "bounds") if isinstance(map_value, Mapping) else _MISSING
            if is_full_snapshot or bounds is not _MISSING and bounds is not None:
                _record_bounds(bounds, current_game_id, selected_game_id, stats)

        teams = _get(game, "teams")
        if teams is _MISSING or teams is None:
            if is_full_snapshot:
                stats.structure_warnings[f"{source}_full_snapshot_teams_missing"] += 1
            continue
        if not isinstance(teams, list):
            stats.structure_warnings[f"{source}_teams_invalid"] += 1
            continue
        for team in teams:
            if not isinstance(team, Mapping):
                stats.structure_warnings[f"{source}_non_object_team"] += 1
                continue
            players = _get(team, "players")
            if players is _MISSING or players is None:
                if is_full_snapshot:
                    stats.structure_warnings[f"{source}_full_snapshot_players_missing"] += 1
                continue
            if not isinstance(players, list):
                stats.structure_warnings[f"{source}_players_invalid"] += 1
                continue
            for player in players:
                if not isinstance(player, Mapping):
                    stats.structure_warnings[f"{source}_non_object_player"] += 1
                    continue
                position = _get(player, "position")
                if not active_state:
                    if position is not _MISSING:
                        stats.inactive_game_state_position_fields += 1
                        stats.inactive_game_state_valid_positions += int(
                            _xy(position) is not None
                        )
                    continue
                _record_position(
                    source=source,
                    player_id=_text(_get(player, "id")),
                    position=position,
                    field_present=position is not _MISSING,
                    full_snapshot_missing=is_full_snapshot,
                    game_id=current_game_id,
                    round_id=fallback_round_id,
                    timestamp=timestamp,
                    selected_game_id=selected_game_id,
                    stats=stats,
                )


def _extract_entity_state(
    event: Mapping[str, Any],
    *,
    entity_name: str,
    event_game_id: str | None,
    event_round_id: str | None,
    timestamp: float | None,
    selected_game_id: str,
    stats: PositionStats,
) -> None:
    """Inspect documented actor/target player state and stateDelta positions."""
    entity = _get(event, entity_name)
    if not isinstance(entity, Mapping) or _norm(_get(entity, "type")) != "player":
        return
    player_id = _text(_get(entity, "id"))
    for field_name in ("state", "stateDelta"):
        state = _get(entity, field_name)
        if not isinstance(state, Mapping):
            continue
        position = _get(state, "position")
        _record_position(
            source=f"{entity_name}.{field_name}",
            player_id=player_id,
            position=position,
            field_present=position is not _MISSING,
            full_snapshot_missing=False,
            game_id=event_game_id,
            round_id=event_round_id,
            timestamp=timestamp,
            selected_game_id=selected_game_id,
            stats=stats,
        )


def _process_envelope(
    envelope: Any, selected_game_id: str, stats: AuditStats
) -> None:
    """Process one envelope with conservative game and round event context."""
    stats.envelopes += 1
    if not isinstance(envelope, Mapping):
        stats.unexpected["non_object_envelope"] += 1
        return
    raw_events = _get(envelope, "events")
    if not isinstance(raw_events, list):
        stats.unexpected["events_array_missing_or_invalid"] += 1
        return

    events = [event for event in raw_events if isinstance(event, Mapping)]
    stats.unexpected["non_object_event"] += len(raw_events) - len(events)
    starts = sum(_event_type(event) == "grid-started-feed" for event in events)
    ends = sum(_event_type(event) == "grid-ended-feed" for event in events)
    if starts:
        stats.feed_starts += starts
        stats.active_game_id = None
        stats.active_round_id = None
    stats.feed_ends += ends
    transitions = [
        transition for event in events if (transition := _lifecycle(event))
    ]
    round_transitions = [
        (event, transition)
        for event in events
        if (transition := _round_lifecycle(event))
    ]
    timestamp = _timestamp(_get(envelope, "occurredAt"))
    has_game_boundary = bool(starts or ends or transitions)
    has_round_boundary = bool(round_transitions)
    inherited_game_id = stats.active_game_id
    inherited_round_id = stats.active_round_id

    contextual_round_transitions: list[tuple[str, str | None, str | None]] = []
    for event in events:
        stats.events += 1
        event_type = _event_type(event)
        if event_type is None:
            stats.unexpected["event_type_missing_or_invalid"] += 1
        if event_type in ("grid-started-feed", "grid-ended-feed"):
            continue
        transition = _lifecycle(event)
        round_transition = _round_lifecycle(event)
        explicit_game_id = _explicit_event_game(event)
        lifecycle_game_id = transition[1] if transition else None
        if lifecycle_game_id:
            event_game_id = lifecycle_game_id
        elif explicit_game_id:
            event_game_id = explicit_game_id
        elif has_game_boundary:
            event_game_id = None
        else:
            event_game_id = inherited_game_id

        if round_transition and round_transition[1]:
            event_round_id = round_transition[1]
        elif has_game_boundary or has_round_boundary:
            event_round_id = None
        elif event_game_id == inherited_game_id:
            event_round_id = inherited_round_id
        else:
            event_round_id = None
        if round_transition:
            contextual_round_transitions.append(
                (round_transition[0], event_game_id, round_transition[1])
            )

        state = _get(event, "seriesState")
        full_flag = _get(event, "includesFullState")
        is_full = type(full_flag) is bool and full_flag
        if state is not _MISSING and state is not None:
            if full_flag is True:
                stats.positions.full_states += 1
            elif full_flag is False:
                stats.positions.partial_states += 1
            else:
                stats.positions.unclassified_states += 1
            _extract_series_state(
                state,
                source="seriesState",
                is_full_snapshot=is_full,
                fallback_game_id=event_game_id,
                fallback_round_id=event_round_id,
                timestamp=timestamp,
                selected_game_id=selected_game_id,
                stats=stats.positions,
            )

        delta = _get(event, "seriesStateDelta")
        if delta is not _MISSING and delta is not None:
            _extract_series_state(
                delta,
                source="seriesStateDelta",
                is_full_snapshot=False,
                fallback_game_id=event_game_id,
                fallback_round_id=event_round_id,
                timestamp=timestamp,
                selected_game_id=selected_game_id,
                stats=stats.positions,
            )
        _extract_entity_state(
            event,
            entity_name="actor",
            event_game_id=event_game_id,
            event_round_id=event_round_id,
            timestamp=timestamp,
            selected_game_id=selected_game_id,
            stats=stats.positions,
        )
        _extract_entity_state(
            event,
            entity_name="target",
            event_game_id=event_game_id,
            event_round_id=event_round_id,
            timestamp=timestamp,
            selected_game_id=selected_game_id,
            stats=stats.positions,
        )

        event_id = _text(_get(event, "id"))
        actor = _get(event, "actor")
        player_id = (
            _text(_get(actor, "id"))
            if isinstance(actor, Mapping) and _norm(_get(actor, "type")) == "player"
            else None
        )
        if event_type == "player-used-ability" and event_id:
            stats.ability_events[event_id].append((event_game_id, player_id))

    if ends:
        stats.active_game_id = None
        stats.active_round_id = None
    elif transitions:
        _apply_lifecycle(transitions, stats)
    if not ends:
        _apply_round_lifecycle(contextual_round_transitions, stats)


def _stream_feed(path: Path, selected_game_id: str) -> AuditStats:
    """Stream a compressed series feed and retain no raw records."""
    stats = AuditStats()
    try:
        for line in _iter_zstd_lines(path):
            try:
                envelope = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                stats.malformed_json += 1
                continue
            _process_envelope(envelope, selected_game_id, stats)
    except AuditError:
        raise
    except _ZSTD_ERRORS as error:
        raise AuditError("The compressed event feed could not be decoded") from error
    except OSError as error:
        raise AuditError("The compressed event feed could not be read") from error
    return stats


def _supplement_position(record: Mapping[str, Any]) -> Any:
    """Return the documented interpolated position, if present."""
    interpolated = _get(record, "interpolated")
    if not isinstance(interpolated, Mapping):
        return _MISSING
    return _get(interpolated, "position")


def _stream_supplement(
    path: Path,
    series_id: str,
    selected_game_id: str,
    feed_stats: AuditStats,
) -> AbilityStats:
    """Stream supplement records and aggregate selected-game joins and quality."""
    stats = AbilityStats()
    try:
        for line in _iter_zstd_lines(path):
            try:
                record = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                stats.malformed_json += 1
                continue
            stats.total_records += 1
            if not isinstance(record, Mapping):
                stats.non_object_records += 1
                continue
            record_game_id = _text(_get(record, "game_id", "gameId"))
            if record_game_id is None:
                stats.missing_game_id += 1
                continue
            if record_game_id != selected_game_id:
                stats.other_game_records += 1
                continue
            stats.selected_game_records += 1
            if _text(_get(record, "series_id", "seriesId")) not in (None, series_id):
                stats.series_id_mismatches += 1

            in_grid = _get(record, "in_grid")
            if in_grid is True:
                stats.in_grid_true += 1
            elif in_grid is False:
                stats.in_grid_false += 1
            else:
                stats.in_grid_unknown += 1

            quality = _text(_get(record, "quality"))
            if quality is None:
                stats.missing_quality += 1
            elif quality in _QUALITY_VALUES:
                stats.quality_counts[quality] += 1
            else:
                stats.unknown_quality += 1

            frame_before = _get(record, "frame_before")
            frame_after = _get(record, "frame_after")
            stats.frame_before += int(frame_before is not _MISSING and frame_before is not None)
            stats.frame_after += int(frame_after is not _MISSING and frame_after is not None)

            position = _supplement_position(record)
            if position is not _MISSING and position is not None:
                stats.interpolated_positions += 1
                if _xyz(position) is not None:
                    stats.interpolated_xyz += 1
                elif _xy(position) is not None:
                    stats.interpolated_xy_only += 1

            grid_event_id = _text(_get(record, "grid_event_id", "gridEventId"))
            if not grid_event_id:
                continue
            stats.records_with_grid_event_id += 1
            stats.supplement_join_ids[grid_event_id] += 1
            matches = feed_stats.ability_events.get(grid_event_id, [])
            if not matches:
                stats.unmatched_records += 1
                continue
            if len(matches) != 1:
                stats.ambiguous_records += 1
                continue
            matched_game_id, matched_player_id = matches[0]
            if matched_game_id is None:
                stats.game_consistency_unknown += 1
                continue
            if matched_game_id != selected_game_id:
                stats.other_game_matches += 1
                continue
            stats.joined_records += 1
            supplement_player_id = _text(_get(record, "player_id", "playerId"))
            if supplement_player_id is None or matched_player_id is None:
                stats.player_consistency_unknown += 1
            elif supplement_player_id == matched_player_id:
                stats.player_matches += 1
            else:
                stats.player_mismatches += 1
    except AuditError:
        raise
    except _ZSTD_ERRORS as error:
        raise AuditError("The compressed ability supplement could not be decoded") from error
    except OSError as error:
        raise AuditError("The compressed ability supplement could not be read") from error
    return stats


def _observation_context(
    observation: PositionObservation,
    invalidated_rounds: set[tuple[str, str]],
) -> tuple[str | None, str | None]:
    """Return only non-conflicting, non-reversed lifecycle context."""
    game_id = None if observation.game_conflict else observation.game_id
    round_id = None if observation.round_conflict else observation.round_id
    if game_id is not None and round_id is not None:
        if (game_id, round_id) in invalidated_rounds:
            round_id = None
    return game_id, round_id


def _classify_interval(
    start: PositionObservation,
    end: PositionObservation,
    invalidated_rounds: set[tuple[str, str]],
) -> str:
    """Classify a gap without bridging unknown or explicit lifecycle boundaries."""
    start_game, start_round = _observation_context(start, invalidated_rounds)
    end_game, end_round = _observation_context(end, invalidated_rounds)
    if start_game is None or end_game is None:
        return "unknown_context"
    if start_game != end_game:
        return "cross_game"
    if start_round is None or end_round is None:
        return "unknown_context"
    if start_round != end_round:
        return "cross_round"
    return "within_round"


def _build_intervals(
    observations: Mapping[tuple[str, float], PositionObservation],
    invalidated_rounds: set[tuple[str, str]],
) -> list[GapInterval]:
    """Build timestamp-adjacent intervals per player from deduplicated positions."""
    by_player: dict[str, list[tuple[float, PositionObservation]]] = defaultdict(list)
    for (player_id, timestamp), observation in observations.items():
        if observation.coordinate_conflict or observation.coordinates is None:
            continue
        by_player[player_id].append((timestamp, observation))

    intervals: list[GapInterval] = []
    for player_id, readings in by_player.items():
        ordered = sorted(readings, key=lambda reading: reading[0])
        for (start_time, start), (end_time, end) in zip(ordered, ordered[1:]):
            seconds = end_time - start_time
            if seconds <= 0:
                continue
            start_game, start_round = _observation_context(start, invalidated_rounds)
            end_game, end_round = _observation_context(end, invalidated_rounds)
            intervals.append(
                GapInterval(
                    player_id=player_id,
                    seconds=seconds,
                    category=_classify_interval(start, end, invalidated_rounds),
                    start_game_id=start_game,
                    end_game_id=end_game,
                    start_round_id=start_round,
                    end_round_id=end_round,
                )
            )
    return intervals


def _position_field_accounting(positions: PositionStats) -> dict[str, int | bool]:
    """Reconcile valid fields into identity/time eligibility and repeated keys."""
    valid_fields = sum(positions.valid_by_source.values())
    keyed_fields = sum(positions.keyed_fields_by_source.values())
    unique_source_keys = sum(len(keys) for keys in positions.source_unique_keys.values())
    all_keys = set().union(*positions.source_unique_keys.values())
    unique_keys = len(all_keys)
    same_source_repeats = sum(
        positions.keyed_fields_by_source[source] - len(keys)
        for source, keys in positions.source_unique_keys.items()
    )
    cross_source_repeats = unique_source_keys - unique_keys
    missing_player_id = positions.positions_without_player_id
    missing_timestamp = positions.positions_without_timestamp
    coordinate_conflict_keys = {
        key for key, _ in positions.source_coordinate_conflicts
    }
    identical_cross_source_keys = sum(
        len(source_values_by_name) > 1
        and len(set(source_values_by_name.values())) == 1
        and key not in coordinate_conflict_keys
        for key, source_values_by_name in positions.source_coordinates_by_key.items()
    )
    conflicting_coordinate_keys = sum(
        len(set(source_values_by_name.values())) > 1
        or key in coordinate_conflict_keys
        for key, source_values_by_name in positions.source_coordinates_by_key.items()
    )
    return {
        "valid_fields": valid_fields,
        "keyed_fields": keyed_fields,
        "missing_player_id": missing_player_id,
        "missing_timestamp": missing_timestamp,
        "unique_keys": unique_keys,
        "same_source_repeats": same_source_repeats,
        "cross_source_repeats": cross_source_repeats,
        "identical_cross_source_keys": identical_cross_source_keys,
        "conflicting_coordinate_keys": conflicting_coordinate_keys,
        "fields_reconcile": valid_fields
        == keyed_fields + missing_player_id + missing_timestamp,
        "keys_reconcile": keyed_fields
        == unique_keys + same_source_repeats + cross_source_repeats,
    }


def _timestamp_distribution(
    keys: Iterable[tuple[str, float]],
) -> tuple[Counter[int], Counter[str], int]:
    """Count observed players per timestamp without exposing timestamp values."""
    players_by_timestamp: dict[float, set[str]] = defaultdict(set)
    per_player: Counter[str] = Counter()
    for player_id, timestamp in keys:
        players_by_timestamp[timestamp].add(player_id)
        per_player[player_id] += 1
    players_per_timestamp = Counter(
        len(player_ids) for player_ids in players_by_timestamp.values()
    )
    return players_per_timestamp, per_player, len(players_by_timestamp)


def _build_coordinate_change_stats(
    observations: Mapping[tuple[str, float], PositionObservation],
    invalidated_rounds: set[tuple[str, str]],
    *,
    max_gap_seconds: float = _MAX_POSITION_COMPARISON_GAP_SECONDS,
) -> CoordinateChangeStats:
    """Compare only consecutive, non-conflicting positions within one round."""
    by_player: dict[str, list[tuple[float, PositionObservation]]] = defaultdict(list)
    for (player_id, timestamp), observation in observations.items():
        by_player[player_id].append((timestamp, observation))

    result = CoordinateChangeStats()
    for player_id, readings in by_player.items():
        ordered = sorted(readings, key=lambda reading: reading[0])
        for (start_time, start), (end_time, end) in zip(ordered, ordered[1:]):
            seconds = end_time - start_time
            if seconds <= 0:
                continue
            category = _classify_interval(start, end, invalidated_rounds)
            if category == "cross_round":
                reason = "excluded_round_boundary"
            elif category == "cross_game":
                reason = "excluded_game_boundary"
            elif category == "unknown_context":
                reason = "excluded_missing_context"
            elif (
                start.coordinate_conflict
                or end.coordinate_conflict
                or start.coordinates is None
                or end.coordinates is None
            ):
                reason = "excluded_coordinate_conflict"
            elif seconds > max_gap_seconds:
                reason = "excluded_large_gap"
            else:
                reason = (
                    "changed"
                    if start.coordinates != end.coordinates
                    else "unchanged"
                )
                assert start.round_id is not None
                result.by_round[start.round_id][reason] += 1
                result.by_round[start.round_id]["compared"] += 1

            result.totals[reason] += 1
            result.by_player[player_id][reason] += 1
    return result


def _percentile(values: list[float], percentile: float) -> float | None:
    """Compute a percentile by linear interpolation over sorted values."""
    if not values:
        return None
    ordered = sorted(values)
    index = percentile * (len(ordered) - 1)
    lower = math.floor(index)
    upper = math.ceil(index)
    fraction = index - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def _interval_summary(intervals: list[GapInterval]) -> dict[str, float | int | None]:
    """Summarize interval durations with counts and standard requested percentiles."""
    values = [interval.seconds for interval in intervals]
    return {
        "count": len(values),
        "min": min(values) if values else None,
        "median": statistics.median(values) if values else None,
        "p90": _percentile(values, 0.90),
        "p95": _percentile(values, 0.95),
        "max": max(values) if values else None,
        "over_1": sum(value > 1 for value in values),
        "over_2": sum(value > 2 for value in values),
        "over_5": sum(value > 5 for value in values),
        "over_10": sum(value > 10 for value in values),
    }


def _percentile_categories(intervals: list[GapInterval], percentile: float) -> str:
    """Identify interval classes contributing order statistics to an interpolated percentile."""
    if not intervals:
        return "n/a"
    ordered = sorted(intervals, key=lambda interval: interval.seconds)
    index = percentile * (len(ordered) - 1)
    lower = math.floor(index)
    upper = math.ceil(index)
    categories = {
        ordered[lower].category,
        ordered[upper].category,
    }
    return ", ".join(sorted(categories))


def _maximum_categories(intervals: list[GapInterval]) -> str:
    """Return all categories tied for the maximum observed gap."""
    if not intervals:
        return "n/a"
    maximum = max(interval.seconds for interval in intervals)
    return ", ".join(
        sorted(
            {
                interval.category
                for interval in intervals
                if interval.seconds == maximum
            }
        )
    )


def _duration_text(value: float | int | None) -> str:
    """Format a duration or mark it unavailable."""
    return f"{value:.3f}" if isinstance(value, (int, float)) else "n/a"


def _round_inventory_complete(
    game_id: str, game: SelectedGameMetadata, feed: AuditStats
) -> bool:
    """Require valid finished-game metadata and closed explicit round IDs."""
    finished = bool(game.finished_values) and all(
        value in {"true", "1", "yes", "finished"}
        for value in game.finished_values
    )
    valid = bool(game.session_validity) and all(
        value in {"true", "1", "yes", "valid"}
        for value in game.session_validity
    )
    rounds = feed.round_inventory.get(game_id, set())
    return (
        finished
        and valid
        and bool(rounds)
        and game_id not in feed.round_inventory_incomplete_games
        and feed.round_context_conflicts == 0
        and all((game_id, round_id) in feed.ended_rounds for round_id in rounds)
    )


def _selected_observations(
    observations: Mapping[tuple[str, float], PositionObservation],
    selected_game_id: str,
) -> dict[tuple[str, float], PositionObservation]:
    """Return observations attributed to one game, excluding context conflicts."""
    return {
        key: observation
        for key, observation in observations.items()
        if observation.game_id == selected_game_id and not observation.game_conflict
    }


def _print_interval_summary(
    label: str, intervals: list[GapInterval], *, thresholds: bool = False
) -> None:
    """Print one interval category's aggregate durations."""
    summary = _interval_summary(intervals)
    print(
        f"  {label}: n={summary['count']}, min={_duration_text(summary['min'])}, "
        f"median={_duration_text(summary['median'])}, "
        f"P90={_duration_text(summary['p90'])}, "
        f"P95={_duration_text(summary['p95'])}, "
        f"max={_duration_text(summary['max'])} seconds"
    )
    if thresholds:
        print(
            f"    Exceeding thresholds: >1s={summary['over_1']}, "
            f">2s={summary['over_2']}, >5s={summary['over_5']}, "
            f">10s={summary['over_10']}"
        )


def _player_rounds(
    player_id: str,
    observations: Mapping[tuple[str, float], PositionObservation],
    selected_game_id: str,
    invalidated_rounds: set[tuple[str, str]],
) -> set[str]:
    """Collect known selected-game rounds with a reliable player observation."""
    rounds: set[str] = set()
    for (observation_player, _), observation in observations.items():
        if observation_player != player_id or observation.coordinates is None:
            continue
        game_id, round_id = _observation_context(observation, invalidated_rounds)
        if game_id == selected_game_id and round_id is not None:
            rounds.add(round_id)
    return rounds


def _print_player_table(
    *,
    positions: PositionStats,
    selected_observations: Mapping[
        tuple[str, float], PositionObservation
    ],
    selected_intervals: list[GapInterval],
    selected_game_id: str,
    game_metadata: SelectedGameMetadata,
    feed: AuditStats,
    timestamp_counts: Counter[str],
) -> None:
    """Print anonymized point-in-time state and minimal round coverage."""
    player_ids = sorted(positions.selected_players)
    labels = {player_id: f"Player {index}" for index, player_id in enumerate(player_ids, 1)}
    inventory = feed.round_inventory.get(selected_game_id, set()) - {
        round_id
        for game_id, round_id in feed.invalidated_rounds
        if game_id == selected_game_id
    }
    inventory_complete = _round_inventory_complete(
        selected_game_id, game_metadata, feed
    )
    print("PER-PLAYER COVERAGE (selected game; anonymized)")
    print(
        "  Player | position timestamps | unambiguous state positions | "
        "Rounds containing at least one valid position observation | "
        "rounds without reliable position | intervals | min | median | P90 | "
        "P95 | max | >1s | >2s | >5s | >10s"
    )
    for player_id in player_ids:
        player_observations = [
            observation
            for (key_player, _), observation in selected_observations.items()
            if key_player == player_id
            and observation.coordinates is not None
            and not observation.coordinate_conflict
        ]
        round_ids = _player_rounds(
            player_id,
            selected_observations,
            selected_game_id,
            feed.invalidated_rounds,
        )
        player_intervals = [
            interval
            for interval in selected_intervals
            if interval.player_id == player_id
            and interval.category == "within_round"
            and interval.start_game_id == selected_game_id
        ]
        summary = _interval_summary(player_intervals)
        rounds_without = (
            str(len(inventory - round_ids)) if inventory_complete else "n/a"
        )
        print(
            f"  {labels[player_id]} | {timestamp_counts[player_id]} | "
            f"{len(player_observations)} | {len(round_ids)} | {rounds_without} | "
            f"{summary['count']} | "
            f"{_duration_text(summary['min'])} | {_duration_text(summary['median'])} | "
            f"{_duration_text(summary['p90'])} | {_duration_text(summary['p95'])} | "
            f"{_duration_text(summary['max'])} | {summary['over_1']} | "
            f"{summary['over_2']} | {summary['over_5']} | {summary['over_10']}"
        )
    if not inventory_complete:
        print(
            "  No-observation round counts are unavailable because the explicit "
            "round inventory is not verified complete."
        )


def _print_coordinate_change_report(
    *,
    changes: CoordinateChangeStats,
    player_ids: list[str],
    round_ids: list[str],
) -> None:
    """Print point-state coordinate comparisons using anonymized labels."""
    player_labels = {
        player_id: f"Player {index}"
        for index, player_id in enumerate(sorted(player_ids), 1)
    }
    round_labels = {
        round_id: f"Round {index}"
        for index, round_id in enumerate(sorted(round_ids), 1)
    }
    compared = changes.totals["changed"] + changes.totals["unchanged"]
    print("COORDINATE CHANGE ANALYSIS")
    print(
        "  Positions remain point-in-time state coverage; unchanged values are "
        "not fresh movement samples."
    )
    print(
        f"  Compared consecutive same-round intervals (<= "
        f"{_MAX_POSITION_COMPARISON_GAP_SECONDS:g}s): {compared:,}; "
        f"changed={changes.totals['changed']:,}; "
        f"unchanged={changes.totals['unchanged']:,}"
    )
    print(
        "  Excluded intervals: "
        f">5s={changes.totals['excluded_large_gap']:,}; "
        f"missing context={changes.totals['excluded_missing_context']:,}; "
        f"round boundary={changes.totals['excluded_round_boundary']:,}; "
        f"game boundary={changes.totals['excluded_game_boundary']:,}; "
        f"conflicting coordinates={changes.totals['excluded_coordinate_conflict']:,}"
    )
    print("  Per-player coordinate comparisons (anonymized):")
    print("  Player | compared | changed | unchanged | >5s excluded | context/boundary excluded")
    for player_id in sorted(player_ids):
        counts = changes.by_player[player_id]
        print(
            f"  {player_labels[player_id]} | "
            f"{counts['changed'] + counts['unchanged']} | "
            f"{counts['changed']} | {counts['unchanged']} | "
            f"{counts['excluded_large_gap']} | "
            f"{counts['excluded_missing_context'] + counts['excluded_round_boundary'] + counts['excluded_game_boundary']}"
        )
    print("  Per-round coordinate comparisons (anonymized):")
    print("  Round | compared | changed | unchanged")
    for round_id in sorted(round_ids):
        counts = changes.by_round[round_id]
        print(
            f"  {round_labels[round_id]} | {counts['compared']} | "
            f"{counts['changed']} | {counts['unchanged']}"
        )


def _print_report(
    *,
    feed_path: Path,
    supplement_path: Path | None,
    feed: AuditStats,
    supplement: AbilityStats | None,
    game_metadata: SelectedGameMetadata,
    selected_game_id: str,
) -> None:
    """Print aggregate metrics only, anonymizing all player identities."""
    positions = feed.positions
    selected_observations = _selected_observations(
        positions.observations, selected_game_id
    )
    reliable_selected = {
        key: observation
        for key, observation in selected_observations.items()
        if observation.coordinates is not None and not observation.coordinate_conflict
    }
    accounting = _position_field_accounting(positions)
    selected_unique_keys = set().union(*positions.source_unique_keys.values())
    timestamp_player_distribution, player_timestamp_counts, timestamp_count = (
        _timestamp_distribution(selected_unique_keys)
    )
    coordinate_changes = _build_coordinate_change_stats(
        selected_observations, feed.invalidated_rounds
    )
    known_rounds = feed.round_inventory.get(selected_game_id, set()) - {
        round_id
        for game_id, round_id in feed.invalidated_rounds
        if game_id == selected_game_id
    }
    series_intervals = _build_intervals(
        positions.observations, feed.invalidated_rounds
    )
    selected_intervals = _build_intervals(
        selected_observations, feed.invalidated_rounds
    )
    series_by_category = {
        category: [item for item in series_intervals if item.category == category]
        for category in (
            "within_round",
            "cross_round",
            "cross_game",
            "unknown_context",
        )
    }
    selected_by_category = {
        category: [item for item in selected_intervals if item.category == category]
        for category in (
            "within_round",
            "cross_round",
            "cross_game",
            "unknown_context",
        )
    }

    print("POSITION COVERAGE")
    print(f"  Selected map: {game_metadata.map_name}")
    feed_size = feed_path.stat().st_size if feed_path.is_file() else None
    print(
        f"  Compressed main feed size: {feed_size:,} bytes"
        if feed_size is not None
        else "  Compressed main feed size: unavailable"
    )
    print(f"  Main feed envelopes: {feed.envelopes:,}; events: {feed.events:,}")
    print("  Selected-game position source coverage:")
    sources = (
        "seriesState",
        "seriesStateDelta",
        "actor.state",
        "target.state",
        "actor.stateDelta",
        "target.stateDelta",
    )
    for source in sources:
        fields = positions.fields_by_source[source]
        valid = positions.valid_by_source[source]
        unique = len(positions.source_unique_keys[source])
        if fields == 0:
            print(f"    {source}: no position fields observed")
        else:
            print(
                f"    {source}: fields={fields:,}; valid x/y={valid:,}; "
                f"unique player/timestamps={unique:,}"
            )
    unique_count = int(accounting["unique_keys"])
    print(
        f"  Unique valid player/timestamp keys: "
        f"{unique_count:,}"
    )
    print(
        f"  Keys with non-conflicting coordinates: {len(reliable_selected):,}"
    )
    print(f"  Coordinate-conflicted player/timestamps: {sum(item.coordinate_conflict for item in selected_observations.values()):,}")
    print(f"  Distinct anonymized players with valid positions: {len(positions.selected_players):,}")
    print(f"  Position fields without reliable game attribution: {positions.unattributed_fields:,}")

    print("POSITION FIELD ACCOUNTING")
    print(f"  Total valid x/y fields: {accounting['valid_fields']:,}")
    print(
        f"  Valid x/y fields with player ID and timestamp: "
        f"{accounting['keyed_fields']:,}"
    )
    print(
        f"  Valid x/y fields missing player identity: "
        f"{accounting['missing_player_id']:,}"
    )
    print(
        f"  Valid x/y fields missing timestamp (player ID present): "
        f"{accounting['missing_timestamp']:,}"
    )
    print(
        f"  Repeated occurrences within the same source: "
        f"{accounting['same_source_repeats']:,}"
    )
    print(
        f"  Repeated occurrences across sources: "
        f"{accounting['cross_source_repeats']:,}"
    )
    print(
        f"  Player/timestamp keys with identical coordinates across sources: "
        f"{accounting['identical_cross_source_keys']:,}"
    )
    print(
        f"  Player/timestamp keys with conflicting coordinates: "
        f"{accounting['conflicting_coordinate_keys']:,}"
    )
    print(f"  Invalid coordinate fields: {positions.invalid_values:,}")
    print(
        "  Reconciliation: valid fields = keyed fields + missing identity + "
        f"missing timestamp: {'PASS' if accounting['fields_reconcile'] else 'FAIL'}"
    )
    print(
        "  Reconciliation: keyed fields = unique keys + same-source repeats + "
        f"cross-source repeats: {'PASS' if accounting['keys_reconcile'] else 'FAIL'}"
    )

    print("POSITION TIMESTAMP DISTRIBUTION")
    print(f"  Distinct timestamps containing valid player positions: {timestamp_count:,}")
    print(
        "  Timestamps containing exactly ten players: "
        f"{timestamp_player_distribution[10]:,}"
    )
    print(
        "  Timestamps containing fewer than ten players: "
        f"{sum(count for players, count in timestamp_player_distribution.items() if players < 10):,}"
    )
    distribution_text = ", ".join(
        f"{players} player(s)={timestamp_player_distribution[players]:,}"
        for players in sorted(timestamp_player_distribution)
    )
    print(
        f"  Players-per-timestamp distribution: {distribution_text or 'none'}"
    )
    labels = {
        player_id: f"Player {index}"
        for index, player_id in enumerate(sorted(positions.selected_players), 1)
    }
    print(
        "  Unique timestamps per anonymized player: "
        + (
            ", ".join(
                f"{labels[player_id]}={player_timestamp_counts[player_id]:,}"
                for player_id in sorted(labels)
            )
            or "none"
        )
    )

    print("SERIES-WIDE GAP CLASSIFICATION")
    print(
        "  Gaps are between timestamped state-position entries, not necessarily "
        "fresh movement samples."
    )
    for category, label in (
        ("within_round", "Within same round"),
        ("cross_round", "Cross-round"),
        ("cross_game", "Cross-game"),
        ("unknown_context", "Round/game context unknown"),
    ):
        _print_interval_summary(
            label,
            series_by_category[category],
            thresholds=category == "within_round",
        )
    print(
        "  Series-wide pooled P95 contributing interval classes: "
        f"{_percentile_categories(series_intervals, 0.95)}"
    )
    print(
        f"  Series-wide maximum interval class: {_maximum_categories(series_intervals)}"
    )

    print("SELECTED GAME GAP ANALYSIS")
    print(
        "  Gaps are between timestamped state-position entries, not necessarily "
        "fresh movement samples."
    )
    print(
        f"  Valid x/y source occurrences (selected game): "
        f"{sum(positions.valid_by_source.values()):,}"
    )
    _print_interval_summary(
        "Unsegmented selected-game intervals (prior comparison)",
        selected_intervals,
    )
    print(
        "  Selected-game pooled P95 contributing interval classes: "
        f"{_percentile_categories(selected_intervals, 0.95)}"
    )
    print(
        f"  Selected-game maximum interval class: "
        f"{_maximum_categories(selected_intervals)}"
    )
    for category, label in (
        ("within_round", "Within same round"),
        ("cross_round", "Cross-round"),
        ("cross_game", "Cross-game"),
        ("unknown_context", "Round context unknown"),
    ):
        _print_interval_summary(
            label,
            selected_by_category[category],
            thresholds=category == "within_round",
        )
    complete = _round_inventory_complete(selected_game_id, game_metadata, feed)
    print(
        f"  Explicit selected-game rounds: {len(known_rounds):,}; inventory "
        f"{'complete' if complete else 'incomplete/unverified'}"
    )
    _print_player_table(
        positions=positions,
        selected_observations=selected_observations,
        selected_intervals=selected_intervals,
        selected_game_id=selected_game_id,
        game_metadata=game_metadata,
        feed=feed,
        timestamp_counts=player_timestamp_counts,
    )
    _print_coordinate_change_report(
        changes=coordinate_changes,
        player_ids=sorted(positions.selected_players),
        round_ids=sorted(known_rounds),
    )

    print("ABILITY SUPPLEMENT")
    if supplement is None:
        print("  Supplement: not declared for the selected series")
    else:
        size = supplement_path.stat().st_size if supplement_path and supplement_path.is_file() else None
        print(f"  File exists: {'yes' if size is not None else 'no'}")
        if size is not None:
            print(f"  Compressed size: {size:,} bytes")
        print(f"  Total records across series: {supplement.total_records:,}")
        print(f"  Records for selected game: {supplement.selected_game_records:,}")
        print(f"  Records for other games: {supplement.other_game_records:,}")
        print(f"  Records missing game_id: {supplement.missing_game_id:,}")
        print(
            f"  in_grid true: {supplement.in_grid_true:,}; false: {supplement.in_grid_false:,}; "
            f"missing/invalid: {supplement.in_grid_unknown:,}"
        )
        print(f"  Records with grid_event_id: {supplement.records_with_grid_event_id:,}")
        print(f"  Records with interpolated position: {supplement.interpolated_positions:,}")
        print(f"  Interpolated positions with valid x/y/z: {supplement.interpolated_xyz:,}")
        print(f"  Interpolated positions with valid x/y only: {supplement.interpolated_xy_only:,}")
        print(f"  frame_before available: {supplement.frame_before:,}")
        print(f"  frame_after available: {supplement.frame_after:,}")
        qualities = [
            f"{quality}: {supplement.quality_counts[quality]}"
            for quality in _QUALITY_VALUES
        ]
        qualities.extend(
            [
                f"missing: {supplement.missing_quality}",
                f"unrecognized: {supplement.unknown_quality}",
            ]
        )
        print(f"  Quality distribution: {', '.join(qualities)}")

    print("ABILITY JOIN COVERAGE")
    if supplement is None:
        print("  Join metrics: unavailable (no supplement declared)")
    else:
        duplicate_ids = sum(count > 1 for count in supplement.supplement_join_ids.values())
        duplicate_records = sum(
            count - 1 for count in supplement.supplement_join_ids.values() if count > 1
        )
        feed_duplicate_ids = sum(
            len(matches) > 1 for matches in feed.ability_events.values()
        )
        print(f"  Distinct supplement join IDs: {len(supplement.supplement_join_ids):,}")
        print(f"  Records joined unambiguously to selected-game ability events: {supplement.joined_records:,}")
        print(f"  Unmatched records with grid_event_id: {supplement.unmatched_records:,}")
        print(f"  Ambiguous records with duplicate feed event IDs: {supplement.ambiguous_records:,}")
        print(f"  IDs found only on another game: {supplement.other_game_matches:,}")
        print(f"  Matched feed IDs with unknown game attribution: {supplement.game_consistency_unknown:,}")
        print(f"  Duplicate supplement join IDs: {duplicate_ids:,} IDs; {duplicate_records:,} repeated records")
        print(f"  Duplicate main-feed ability event IDs: {feed_duplicate_ids:,}")
        print(
            f"  Joined player IDs consistent: {supplement.player_matches:,}; "
            f"mismatched: {supplement.player_mismatches:,}; "
            f"not verifiable: {supplement.player_consistency_unknown:,}"
        )
        print(f"  Selected supplement records with inconsistent series_id: {supplement.series_id_mismatches:,}")

    print("COORDINATE INFORMATION")
    print("  GRID main-feed positions: documented x/y in VALORANT game units (centimetres)")
    print("  Supplement positions: documented x/y/z in centimetres; z is up")
    complete_bounds = (
        positions.bounds_present > 0
        and positions.bounds_missing == 0
        and positions.bounds_unrecognized == 0
        and len(positions.bounds_ranges) == 1
    )
    if complete_bounds:
        min_x, max_x, min_y, max_y = next(iter(positions.bounds_ranges))
        in_bounds = 0
        out_of_bounds = 0
        for observation in reliable_selected.values():
            assert observation.coordinates is not None
            x, y = observation.coordinates
            if min_x <= x <= max_x and min_y <= y <= max_y:
                in_bounds += 1
            else:
                out_of_bounds += 1
        checked = in_bounds + out_of_bounds
        percent_out = (out_of_bounds / checked * 100) if checked else 0.0
        print(
            "  Recognized finite playable bounds: complete (numeric coordinates withheld)"
        )
        print(
            f"  Unique selected-game positions inside/outside inclusive bounds: "
            f"{in_bounds:,}/{out_of_bounds:,} ({percent_out:.2f}% outside)"
        )
        print("  Coordinate normalization is mathematically possible from these spans.")
    elif len(positions.bounds_ranges) > 1:
        print("  Bounds are conflicting; x/y range validation is unavailable.")
        print("  Coordinate normalization is not established.")
    else:
        print("  Complete finite x/y bounds are not established.")
        print("  Coordinate normalization is not established.")
    print("  Coordinate orientation still requires visual calibration.")
    print("  Bounds describe playable extents, not actual map wall geometry.")

    print("DATA QUALITY")
    print(f"  Malformed main-feed JSON records: {feed.malformed_json:,}")
    print(f"  Main-feed unexpected structures: {sum(feed.unexpected.values()):,}")
    print(f"  Full/partial/unclassified seriesState payloads: {positions.full_states:,}/{positions.partial_states:,}/{positions.unclassified_states:,}")
    print(f"  Selected-game full-snapshot player entries without position field: {positions.full_snapshot_missing_fields:,}")
    print(f"  Selected-game explicit missing position values: {positions.missing_values:,}")
    print(f"  Selected-game invalid position values: {positions.invalid_values:,}")
    print(
        f"  Position fields in non-active/unattributed game-state entries excluded: "
        f"{positions.inactive_game_state_position_fields:,} "
        f"({positions.inactive_game_state_valid_positions:,} valid x/y)"
    )
    print(f"  Valid positions without player ID: {positions.positions_without_player_id:,}")
    print(f"  Valid identified positions without reliable timestamp: {positions.positions_without_timestamp:,}")
    print(f"  Round-boundary markers missing IDs: starts={feed.round_start_markers_missing_id:,}; ends={feed.round_end_markers_missing_id:,}")
    print(f"  Game lifecycle context conflicts: {feed.lifecycle_conflicts:,}")
    print(f"  Round context conflicts: {feed.round_context_conflicts:,}")
    if supplement is not None:
        print(f"  Malformed supplement JSON records: {supplement.malformed_json:,}")
        print(f"  Non-object supplement records: {supplement.non_object_records:,}")
    for issue, count in sorted(positions.structure_warnings.items()):
        print(f"  State structure warning ({issue}): {count:,}")

    print("SUPPORTED CAPABILITIES")
    print("  Position-bearing state values can be attributed by source and explicit game/round context.")
    print("  Coordinate changes are compared only within a round and across gaps of 5 seconds or less.")
    print("  Point-in-time state coverage does not establish continuous movement tracking.")
    if supplement is not None:
        print("  Ability supplement provides cast-centered movement samples, not continuous player tracking.")

    print("UNSUPPORTED CAPABILITIES")
    print("  Incomplete round IDs cannot establish per-round absence counts.")
    print("  Coordinate bounds do not supply orientation calibration or map wall geometry.")
    print("  GRID state documentation does not provide map artwork or establish its licensing.")


def _nonempty(value: str) -> str:
    """Reject blank command-line identifiers."""
    result = value.strip()
    if not result:
        raise argparse.ArgumentTypeError("value must not be empty")
    return result


def _data_directory(value: str) -> Path:
    """Parse a non-empty local GRID data directory."""
    if not value.strip():
        raise argparse.ArgumentTypeError("directory must not be empty")
    return Path(value).expanduser()


def build_parser() -> argparse.ArgumentParser:
    """Build the audit CLI; --help exits before any local file access."""
    parser = argparse.ArgumentParser(
        description="Audit aggregate GRID player-position and ability-supplement coverage."
    )
    parser.add_argument(
        "--data-dir",
        type=_data_directory,
        default=os.environ.get("STL_DATA_DIR") or None,
        help="GRID repository root (defaults to STL_DATA_DIR)",
    )
    parser.add_argument(
        "--series-id",
        type=_nonempty,
        default=DEFAULT_SERIES_ID,
        help=f"series ID (default: {DEFAULT_SERIES_ID})",
    )
    parser.add_argument(
        "--game-id",
        type=_nonempty,
        default=DEFAULT_GAME_ID,
        help=f"game ID (default: {DEFAULT_GAME_ID})",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse arguments, validate metadata, stream local files, and print aggregates."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.data_dir is None:
        parser.error("--data-dir is required unless STL_DATA_DIR is set")
    data_root = args.data_dir.resolve()
    if not data_root.is_dir():
        parser.error("--data-dir must point to an existing GRID repository")

    try:
        series = _series_row(data_root / "val" / "series.csv", args.series_id)
        game_metadata = _selected_game_metadata(
            data_root / "meta" / "games.csv", args.series_id, args.game_id
        )
        feed_path = _local_zst_path(data_root, series, "file", "Series feed")
        if feed_path is None:
            raise AuditError("Selected series row has no event feed path")
        if not feed_path.is_file():
            raise AuditError("Selected compressed event feed does not exist")
        supplement_path = _local_zst_path(
            data_root, series, "ability_supplement", "Ability supplement"
        )
        if supplement_path is not None and not supplement_path.is_file():
            raise AuditError("Selected compressed ability supplement does not exist")
        feed_stats = _stream_feed(feed_path, args.game_id)
        supplement_stats = (
            _stream_supplement(
                supplement_path, args.series_id, args.game_id, feed_stats
            )
            if supplement_path is not None
            else None
        )
    except AuditError as error:
        parser.error(str(error))
    except OSError as error:
        parser.error(f"Could not access selected GRID files: {error.strerror or 'I/O error'}")

    _print_report(
        feed_path=feed_path,
        supplement_path=supplement_path,
        feed=feed_stats,
        supplement=supplement_stats,
        game_metadata=game_metadata,
        selected_game_id=args.game_id,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
