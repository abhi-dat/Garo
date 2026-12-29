"""Read-only, aggregate diagnostics for one compressed GRID series feed."""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import re
import sys
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

try:
    import zstandard as _zstandard
except ImportError:  # Python 3.14+ also provides a standard-library Zstandard API.
    _zstandard = None

try:
    from compression import zstd as _stdlib_zstd
except ImportError:  # Python 3.12/3.13 without the third-party dependency.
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


class InspectionError(Exception):
    """Raised when required local metadata or the selected feed is invalid."""


@dataclass
class GameMetadata:
    """Only the selected game's aggregate metadata needed for the report."""

    found: bool = False
    map_names: set[str] = field(default_factory=set)
    finished_values: set[str] = field(default_factory=set)
    sessions: set[str] = field(default_factory=set)
    session_validity: set[str] = field(default_factory=set)


@dataclass
class FeedStats:
    """Aggregate feed metrics; no individual event or player data is retained."""

    physical_records: int = 0
    envelopes: int = 0
    events: int = 0
    malformed_json: int = 0
    unexpected: Counter[str] = field(default_factory=Counter)
    event_types: Counter[str] = field(default_factory=Counter)
    missing_event_types: int = 0

    earliest_timestamp: tuple[float, str] | None = None
    latest_timestamp: tuple[float, str] | None = None
    missing_timestamps: int = 0
    invalid_timestamps: int = 0

    min_sequence: int | None = None
    max_sequence: int | None = None
    missing_sequences: int = 0
    invalid_sequences: int = 0
    duplicate_envelope_sequences: int = 0
    out_of_order_sequences: int = 0
    previous_sequence: int | None = None
    sequence_ranges: dict[int, tuple[int, int]] = field(default_factory=dict)

    full_states: int = 0
    partial_states: int = 0
    unclassified_states: int = 0
    missing_state_payloads: int = 0
    missing_full_state_flags: int = 0
    invalid_full_state_flags: int = 0

    reversals: int = 0
    kills: int = 0
    damage: int = 0
    abilities: int = 0
    rounds: int = 0
    spikes: int = 0

    feed_starts: int = 0
    feed_ends: int = 0
    boundary_envelopes: deque[int] = field(default_factory=lambda: deque(maxlen=20))
    feed_segment: int = 0

    active_game_id: str | None = None
    selected_game_events: int = 0
    unattributed_events: int = 0
    attribution_conflicts: int = 0
    lifecycle_transitions: int = 0


def _norm(value: Any) -> str:
    """Normalize field names for case- and punctuation-insensitive lookup."""
    return "".join(char.lower() for char in str(value) if char.isalnum())


def _get(mapping: Mapping[str, Any], *names: str) -> Any:
    """Return a field by normalized key, or a sentinel when it is absent."""
    wanted = {_norm(name) for name in names}
    for key, value in mapping.items():
        if _norm(key) in wanted:
            return value
    return _MISSING


def _text(value: Any) -> str | None:
    """Convert a non-structured value to trimmed text."""
    if value is _MISSING or value is None or isinstance(value, (Mapping, list, tuple)):
        return None
    result = str(value).strip()
    return result or None


def _csv_rows(path: Path, label: str) -> Iterable[dict[str, str]]:
    """Yield rows from a required CSV without loading the complete table."""
    if not path.is_file():
        raise InspectionError(f"Required metadata file is missing: {label}")
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as source:
            reader = csv.DictReader(source)
            if not reader.fieldnames:
                raise InspectionError(f"Metadata file has no header: {label}")
            yield from reader
    except (OSError, UnicodeError, csv.Error) as error:
        raise InspectionError(f"Could not read metadata file: {label}") from error


def _series_row(series_csv: Path, series_id: str) -> dict[str, str]:
    """Find the selected series in the documented VALORANT index."""
    for row in _csv_rows(series_csv, "val/series.csv"):
        if _text(_get(row, "series_id")) == series_id:
            return row
    raise InspectionError("Selected series was not found in val/series.csv")


def _game_metadata(
    games_csv: Path, series_id: str, game_id: str
) -> GameMetadata:
    """Aggregate selected game rows, including per-feed-session metadata."""
    metadata = GameMetadata()
    for row in _csv_rows(games_csv, "meta/games.csv"):
        if _text(_get(row, "title")) not in (None, "val"):
            continue
        if (
            _text(_get(row, "series_id")) != series_id
            or _text(_get(row, "game_id")) != game_id
        ):
            continue
        metadata.found = True
        map_name = _text(_get(row, "map", "map_name"))
        if map_name:
            metadata.map_names.add(map_name)
        finished = _text(_get(row, "finished"))
        if finished:
            metadata.finished_values.add(finished.lower())
        session = _text(_get(row, "session"))
        if session:
            metadata.sessions.add(session)
        validity = _text(_get(row, "session_valid"))
        if validity:
            metadata.session_validity.add(validity.lower())
    return metadata


def _feed_path(data_root: Path, series_row: Mapping[str, Any]) -> Path:
    """Resolve the feed path recorded in the selected series row."""
    relative = _text(_get(series_row, "file"))
    if not relative:
        raise InspectionError("Selected series row has no file path")
    root = data_root.resolve()
    path = Path(relative)
    resolved = (path if path.is_absolute() else root / path).resolve()
    if root not in resolved.parents or resolved.suffix.lower() != ".zst":
        raise InspectionError("Series feed path is not a local .zst file under --data-dir")
    return resolved


def _timestamp(value: Any) -> tuple[float, str] | None:
    """Convert an envelope timestamp to a comparable UTC value."""
    text = _text(value)
    if text is None:
        return None
    try:
        number = float(text)
    except ValueError:
        number = None
    if number is not None:
        if not math.isfinite(number):
            return None
        if abs(number) >= 100_000_000_000:
            number /= 1000
        return number, text[:64]
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp(), text[:64]


def _sequence(value: Any) -> int | None:
    """Parse an envelope sequence number as an integer."""
    if isinstance(value, bool) or value is _MISSING or value is None:
        return None
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    return result


def _event_type(event: Mapping[str, Any]) -> str | None:
    """Read the documented event type without using player or target names."""
    value = _text(_get(event, "type"))
    return value if value and _EVENT_TYPE_PATTERN.fullmatch(value) else None


def _target_game_id(event: Mapping[str, Any]) -> str | None:
    """Extract a game ID only when the lifecycle target is explicitly a game."""
    target = _get(event, "target")
    if not isinstance(target, Mapping) or _norm(_get(target, "type")) != "game":
        return None
    return _text(_get(target, "id"))


def _explicit_event_game_id(event: Mapping[str, Any]) -> str | None:
    """Read only explicit game identity fields; do not infer from player state."""
    for mapping in (event, _get(event, "seriesState")):
        if not isinstance(mapping, Mapping):
            continue
        direct = _text(_get(mapping, "game_id", "gameId"))
        if direct:
            return direct
        game = _get(mapping, "game")
        if isinstance(game, Mapping):
            game_id = _text(_get(game, "id", "game_id", "gameId"))
            if game_id:
                return game_id
    return None


def _lifecycle(event: Mapping[str, Any]) -> tuple[str, str | None] | None:
    """Identify game lifecycle operations and their explicit target IDs."""
    event_type = _event_type(event)
    target_id = _target_game_id(event)
    operations = {
        "series-started-game": "start",
        "series-ended-game": "end",
        "series-!started-game": "reverse_start",
        "series-!ended-game": "reverse_end",
    }
    operation = operations.get(event_type or "")
    return (operation, target_id) if operation else None


def _state_game_ids(event: Mapping[str, Any]) -> set[str]:
    """Collect game IDs explicitly present in seriesState for validation only."""
    state = _get(event, "seriesState")
    if not isinstance(state, Mapping):
        return set()
    games = _get(state, "games")
    if not isinstance(games, list):
        return set()
    result = set()
    for game in games:
        if isinstance(game, Mapping):
            game_id = _text(_get(game, "id", "game_id", "gameId"))
            if game_id:
                result.add(game_id)
    return result


def _count_state(event: Mapping[str, Any], stats: FeedStats) -> None:
    """Count state classification from each event's includesFullState flag."""
    payload = _get(event, "seriesState")
    flag = _get(event, "includesFullState")
    if payload is _MISSING or payload is None:
        stats.missing_state_payloads += 1
        if flag is _MISSING:
            stats.missing_full_state_flags += 1
        elif type(flag) is not bool:
            stats.invalid_full_state_flags += 1
        return
    if flag is _MISSING:
        stats.missing_full_state_flags += 1
        stats.unclassified_states += 1
    elif type(flag) is not bool:
        stats.invalid_full_state_flags += 1
        stats.unclassified_states += 1
    elif flag:
        stats.full_states += 1
    else:
        stats.partial_states += 1


def _count_event_type(event: Mapping[str, Any], stats: FeedStats) -> None:
    """Count taxonomy categories using only the documented event type."""
    event_type = _event_type(event)
    if event_type is None:
        stats.missing_event_types += 1
        stats.unexpected["event_missing_type"] += 1
        return
    stats.event_types[event_type] += 1
    lowered = event_type.lower()
    stats.kills += int("killed-player" in lowered or "eliminated-player" in lowered)
    stats.damage += int("damaged-player" in lowered or "damage" in lowered)
    stats.abilities += int("used-ability" in lowered or "ability" in lowered)
    stats.rounds += int("round" in lowered)
    stats.spikes += int(
        any(word in lowered for word in ("spike", "bomb", "plantbomb", "defusebomb"))
    )
    stats.reversals += int("-!" in lowered)


def _count_envelope_timestamp(envelope: Mapping[str, Any], stats: FeedStats) -> None:
    """Count and order the documented envelope-level occurredAt timestamp."""
    raw = _get(envelope, "occurredAt")
    if raw is _MISSING or raw is None or raw == "":
        stats.missing_timestamps += 1
        return
    parsed = _timestamp(raw)
    if parsed is None:
        stats.invalid_timestamps += 1
    elif stats.earliest_timestamp is None or parsed[0] < stats.earliest_timestamp[0]:
        stats.earliest_timestamp = parsed
    if parsed is not None and (
        stats.latest_timestamp is None or parsed[0] > stats.latest_timestamp[0]
    ):
        stats.latest_timestamp = parsed


def _record_sequence(
    envelope: Mapping[str, Any], stats: FeedStats, starts_new_session: bool
) -> None:
    """Check sequence numbers once per envelope, resetting on feed-start markers."""
    if starts_new_session:
        stats.previous_sequence = None
        stats.feed_segment += 1
    raw = _get(envelope, "sequenceNumber")
    if raw is _MISSING or raw is None or raw == "":
        stats.missing_sequences += 1
        return
    sequence = _sequence(raw)
    if sequence is None:
        stats.invalid_sequences += 1
        return
    stats.min_sequence = (
        sequence if stats.min_sequence is None else min(stats.min_sequence, sequence)
    )
    stats.max_sequence = (
        sequence if stats.max_sequence is None else max(stats.max_sequence, sequence)
    )
    segment_range = stats.sequence_ranges.get(stats.feed_segment)
    stats.sequence_ranges[stats.feed_segment] = (
        (sequence, sequence)
        if segment_range is None
        else (min(segment_range[0], sequence), max(segment_range[1], sequence))
    )
    if stats.previous_sequence == sequence:
        stats.duplicate_envelope_sequences += 1
    elif stats.previous_sequence is not None and sequence < stats.previous_sequence:
        stats.out_of_order_sequences += 1
    stats.previous_sequence = sequence


def _apply_lifecycle(
    transitions: list[tuple[str, str | None]], stats: FeedStats
) -> None:
    """Update active game context after an envelope's event list is accounted."""
    if not transitions:
        return
    stats.lifecycle_transitions += len(transitions)
    if len(transitions) != 1:
        stats.attribution_conflicts += 1
        stats.active_game_id = None
        return
    operation, game_id = transitions[0]
    if game_id is None:
        stats.attribution_conflicts += 1
        stats.active_game_id = None
    elif operation == "start":
        stats.active_game_id = game_id
    elif operation == "end":
        if stats.active_game_id not in (None, game_id):
            stats.attribution_conflicts += 1
        stats.active_game_id = None
    elif operation == "reverse_start":
        if stats.active_game_id not in (None, game_id):
            stats.attribution_conflicts += 1
        stats.active_game_id = None
    elif operation == "reverse_end":
        if stats.active_game_id not in (None, game_id):
            stats.attribution_conflicts += 1
            stats.active_game_id = None
        else:
            stats.active_game_id = game_id


def _process_envelope(
    envelope: Any, stats: FeedStats, selected_game_id: str
) -> None:
    """Process one parsed JSONL envelope and its events in bounded memory."""
    stats.envelopes += 1
    if not isinstance(envelope, Mapping):
        stats.unexpected["non_object_envelope"] += 1
        return
    events_value = _get(envelope, "events")
    if not isinstance(events_value, list):
        stats.unexpected["missing_or_invalid_events_array"] += 1
        _count_envelope_timestamp(envelope, stats)
        _record_sequence(envelope, stats, False)
        return

    events: list[Mapping[str, Any]] = []
    transitions: list[tuple[str, str | None]] = []
    feed_starts = 0
    feed_ends = 0
    for value in events_value:
        if not isinstance(value, Mapping):
            stats.unexpected["non_object_event"] += 1
            continue
        events.append(value)
        event_type = _event_type(value)
        if event_type == "grid-started-feed":
            feed_starts += 1
        elif event_type == "grid-ended-feed":
            feed_ends += 1
        transition = _lifecycle(value)
        if transition:
            transitions.append(transition)

    new_session = feed_starts > 0
    if new_session:
        stats.feed_starts += feed_starts
        stats.boundary_envelopes.append(stats.envelopes)
        stats.active_game_id = None
    stats.feed_ends += feed_ends
    if feed_ends:
        stats.active_game_id = None

    _record_sequence(envelope, stats, new_session)
    _count_envelope_timestamp(envelope, stats)

    transition_envelope = bool(transitions)
    feed_boundary_envelope = bool(feed_starts or feed_ends)
    inherited_game_id = stats.active_game_id
    for event in events:
        stats.events += 1
        _count_event_type(event, stats)
        _count_state(event, stats)

        explicit_game_id = _explicit_event_game_id(event)
        target_game_id = _target_game_id(event)
        event_transition = _lifecycle(event)
        if event_transition and target_game_id:
            associated_game_id = target_game_id
        elif explicit_game_id:
            associated_game_id = explicit_game_id
        elif transition_envelope or feed_boundary_envelope:
            associated_game_id = None
        else:
            associated_game_id = inherited_game_id

        state_ids = _state_game_ids(event)
        if (
            associated_game_id
            and state_ids
            and _get(event, "includesFullState") is True
            and associated_game_id not in state_ids
        ):
            stats.attribution_conflicts += 1
            associated_game_id = None

        if associated_game_id == selected_game_id:
            stats.selected_game_events += 1
        elif associated_game_id is None:
            stats.unattributed_events += 1

    _apply_lifecycle(transitions, stats)


def _iter_zstd_lines(path: Path) -> Iterable[bytes]:
    """Yield decompressed JSONL lines using a streaming Zstandard reader."""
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
        raise InspectionError(
            "Zstandard support is unavailable; install the declared zstandard dependency"
        )


def _stream_feed(path: Path, selected_game_id: str) -> FeedStats:
    """Stream a compressed feed; retain counters, not feed records."""
    stats = FeedStats()
    try:
        for line in _iter_zstd_lines(path):
            stats.physical_records += 1
            try:
                envelope = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                stats.malformed_json += 1
                continue
            _process_envelope(envelope, stats, selected_game_id)
    except InspectionError:
        raise
    except _ZSTD_ERRORS as error:
        raise InspectionError("The compressed event feed could not be decoded") from error
    except OSError as error:
        raise InspectionError("The compressed event feed could not be read") from error
    return stats


def _display_values(values: set[str]) -> str:
    """Format short metadata values without exposing unrelated columns."""
    return ", ".join(sorted(values)) if values else "unknown"


def _finished_status(values: set[str]) -> str:
    """Normalize the selected game's metadata completion value."""
    if not values:
        return "unknown"
    normalized = {
        "finished" if value in {"true", "1", "yes", "finished"} else
        "not finished" if value in {"false", "0", "no", "unfinished"} else
        "unknown"
        for value in values
    }
    return _display_values(normalized)


def _print_report(
    feed_path: Path,
    stats: FeedStats,
    game: GameMetadata,
) -> None:
    """Print aggregate diagnostic information only."""
    size = feed_path.stat().st_size if feed_path.is_file() else None
    print("FEED")
    print(f"  File exists: {'yes' if size is not None else 'no'}")
    print(f"  Compressed size: {size:,} bytes" if size is not None else "  Compressed size: unavailable")
    print(f"  Physical JSONL records: {stats.physical_records:,}")
    print(f"  Total envelopes: {stats.envelopes:,}")
    print(f"  Total individual events: {stats.events:,}")
    print(
        "  Earliest timestamp: "
        + (stats.earliest_timestamp[1] if stats.earliest_timestamp else "unavailable")
    )
    print(
        "  Latest timestamp: "
        + (stats.latest_timestamp[1] if stats.latest_timestamp else "unavailable")
    )
    sequence_range = (
        f"{stats.min_sequence} to {stats.max_sequence}"
        if stats.min_sequence is not None
        else "unavailable"
    )
    print(f"  Envelope sequence range: {sequence_range}")
    if stats.sequence_ranges:
        print(
            "  Sequence ranges by observed feed segment: "
            + ", ".join(
                f"{segment}: {bounds[0]}-{bounds[1]}"
                for segment, bounds in sorted(stats.sequence_ranges.items())
            )
        )
    print(f"  Duplicate envelope sequences: {stats.duplicate_envelope_sequences:,}")
    print(f"  Out-of-order envelope sequences: {stats.out_of_order_sequences:,}")
    print(
        f"  Observed grid-started-feed markers: {stats.feed_starts:,}; "
        f"grid-ended-feed markers: {stats.feed_ends:,}"
    )
    print(f"  Feed sessions observed from start markers: {stats.feed_starts:,}")
    if stats.boundary_envelopes:
        print(
            "  Start-marker envelope positions (first/last 20): "
            + ", ".join(str(position) for position in stats.boundary_envelopes)
        )

    print("EVENTS")
    print(f"  Event type frequency: {dict(sorted(stats.event_types.items()))}")
    print(
        f"  Full states: {stats.full_states:,}; partial states: {stats.partial_states:,}; "
        f"unclassified states: {stats.unclassified_states:,}"
    )
    print(f"  Reversal events: {stats.reversals:,}")
    print(f"  Kill events: {stats.kills:,}")
    print(f"  Damage events: {stats.damage:,}")
    print(f"  Ability events: {stats.abilities:,}")
    print(f"  Round events: {stats.rounds:,}")
    print(f"  Spike events: {stats.spikes:,}")

    print("GAME")
    print(f"  Selected game exists in meta/games.csv: {'yes' if game.found else 'no'}")
    print(f"  Map: {_display_values(game.map_names)}")
    print(f"  Finished status: {_finished_status(game.finished_values)}")
    print(f"  Metadata session values: {_display_values(game.sessions)}")
    print(f"  Metadata session_valid values: {_display_values(game.session_validity)}")
    print(f"  Events attributed to selected game: {stats.selected_game_events:,}")
    print(f"  Events without reliable game attribution: {stats.unattributed_events:,}")
    print(f"  Game attribution/state conflicts: {stats.attribution_conflicts:,}")

    print("DATA QUALITY")
    print(f"  Malformed JSON records: {stats.malformed_json:,}")
    print(f"  Missing envelope timestamps: {stats.missing_timestamps:,}")
    print(f"  Invalid envelope timestamps: {stats.invalid_timestamps:,}")
    print(f"  Missing envelope sequence numbers: {stats.missing_sequences:,}")
    print(f"  Invalid envelope sequence numbers: {stats.invalid_sequences:,}")
    print(f"  Events missing type: {stats.missing_event_types:,}")
    print(f"  Events missing seriesState: {stats.missing_state_payloads:,}")
    print(f"  Events missing includesFullState: {stats.missing_full_state_flags:,}")
    print(f"  Events with invalid includesFullState: {stats.invalid_full_state_flags:,}")
    print(f"  Unexpected feed structures: {sum(stats.unexpected.values()):,}")
    for category, count in sorted(stats.unexpected.items()):
        print(f"    {category}: {count:,}")

    warnings = []
    if stats.feed_starts != stats.feed_ends:
        warnings.append("observed feed start and end marker counts do not match")
    if stats.feed_starts == 0:
        warnings.append("no grid-started-feed boundary was observed")
    if stats.duplicate_envelope_sequences:
        warnings.append("repeated sequenceNumber values occurred on adjacent envelopes")
    if stats.out_of_order_sequences:
        warnings.append("sequenceNumber regressed within an observed feed session")
    if stats.missing_full_state_flags or stats.invalid_full_state_flags:
        warnings.append("some events cannot be classified by includesFullState")
    if stats.missing_state_payloads:
        warnings.append("some events have no seriesState payload")
    if stats.attribution_conflicts:
        warnings.append("game lifecycle and full-state identity evidence conflicted")
    if stats.unattributed_events:
        warnings.append("some events have no reliable game association")
    if warnings:
        for warning in warnings:
            print(f"  Reconstruction warning: {warning}")
    else:
        print("  Reconstruction warnings: none from aggregate checks")


def _nonempty(value: str) -> str:
    """Reject blank command-line identifiers."""
    result = value.strip()
    if not result:
        raise argparse.ArgumentTypeError("value must not be empty")
    return result


def _data_directory(value: str) -> Path:
    """Parse a non-empty local GRID data directory argument."""
    if not value.strip():
        raise argparse.ArgumentTypeError("directory must not be empty")
    return Path(value).expanduser()


def build_parser() -> argparse.ArgumentParser:
    """Build the inspector CLI; argparse handles --help before any file access."""
    parser = argparse.ArgumentParser(
        description="Stream and report aggregate diagnostics for a GRID series feed."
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
        help=f"game ID to attribute (default: {DEFAULT_GAME_ID})",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments, inspect local metadata, then stream one feed."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.data_dir is None:
        parser.error("--data-dir is required unless STL_DATA_DIR is set")
    data_root = args.data_dir.expanduser()
    if not data_root.is_dir():
        parser.error("--data-dir must point to an existing GRID repository")

    try:
        series = _series_row(data_root / "val" / "series.csv", args.series_id)
        game = _game_metadata(
            data_root / "meta" / "games.csv", args.series_id, args.game_id
        )
        feed_path = _feed_path(data_root, series)
        if not feed_path.is_file():
            raise InspectionError("Selected compressed event feed does not exist")
        stats = _stream_feed(feed_path, args.game_id)
    except InspectionError as error:
        parser.error(str(error))
    except OSError as error:
        parser.error(f"Could not access selected GRID files: {error.strerror or 'I/O error'}")

    _print_report(feed_path, stats, game)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
