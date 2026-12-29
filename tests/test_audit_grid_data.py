"""Synthetic-only tests for the GRID position and supplement audit."""

from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from scripts import audit_grid_data


SERIES_ID = "synthetic-series"
GAME_ONE = "synthetic-game-one"
GAME_TWO = "synthetic-game-two"
ROUND_ONE = "synthetic-round-one"
ROUND_TWO = "synthetic-round-two"
ROUND_GAME_TWO = "synthetic-round-game-two"
PLAYER_ONE = "synthetic-player-one"
PLAYER_TWO = "synthetic-player-two"
_ABSENT = object()

try:
    import zstandard
except ImportError:
    from compression import zstd as _stdlib_zstd

    def _compress(data: bytes) -> bytes:
        return _stdlib_zstd.compress(data)
else:

    def _compress(data: bytes) -> bytes:
        return zstandard.ZstdCompressor().compress(data)


def _player(player_id: str, position: object = _ABSENT) -> dict[str, object]:
    result: dict[str, object] = {"id": player_id}
    if position is not _ABSENT:
        result["position"] = position
    return result


def _game(
    game_id: str,
    players: list[dict[str, object]],
    *,
    bounds: object = _ABSENT,
) -> dict[str, object]:
    map_data: dict[str, object] = {"name": "Synthetic Map"}
    if bounds is not _ABSENT:
        map_data["bounds"] = bounds
    return {
        "id": game_id,
        "map": map_data,
        "teams": [{"id": "synthetic-team", "players": players}],
    }


def _state(*games: dict[str, object]) -> dict[str, object]:
    return {"games": list(games)}


def _event(
    event_type: str,
    event_id: str,
    *,
    actor_type: str = "player",
    actor_id: str = PLAYER_ONE,
    target_type: str = "ability",
    target_id: str = "synthetic-ability",
    state: object = _ABSENT,
    delta: object = _ABSENT,
    full: object = _ABSENT,
    actor_state: object = _ABSENT,
    actor_delta: object = _ABSENT,
    target_state: object = _ABSENT,
) -> dict[str, object]:
    actor: dict[str, object] = {"type": actor_type, "id": actor_id}
    if actor_state is not _ABSENT:
        actor["state"] = actor_state
    if actor_delta is not _ABSENT:
        actor["stateDelta"] = actor_delta
    target: dict[str, object] = {"type": target_type, "id": target_id}
    if target_state is not _ABSENT:
        target["state"] = target_state
    event: dict[str, object] = {
        "id": event_id,
        "type": event_type,
        "actor": actor,
        "action": "synthetic-action",
        "target": target,
    }
    if state is not _ABSENT:
        event["seriesState"] = state
    if delta is not _ABSENT:
        event["seriesStateDelta"] = delta
    if full is not _ABSENT:
        event["includesFullState"] = full
    return event


def _envelope(second: int, *events: dict[str, object]) -> dict[str, object]:
    timestamp = datetime(2025, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=second)
    return {
        "occurredAt": timestamp.isoformat().replace("+00:00", "Z"),
        "sequenceNumber": second + 1,
        "events": list(events),
    }


def _record(
    game_id: str,
    *,
    event_id: str | None = None,
    player_id: str = PLAYER_ONE,
    quality: object = "ok",
    in_grid: object = True,
    position: object = _ABSENT,
    frame_before: object = _ABSENT,
    frame_after: object = _ABSENT,
) -> dict[str, object]:
    result: dict[str, object] = {
        "series_id": SERIES_ID,
        "game_id": game_id,
        "grid_event_id": event_id,
        "player_id": player_id,
        "in_grid": in_grid,
    }
    if quality is not _ABSENT:
        result["quality"] = quality
    if position is not _ABSENT:
        result["interpolated"] = {"position": position}
    if frame_before is not _ABSENT:
        result["frame_before"] = frame_before
    if frame_after is not _ABSENT:
        result["frame_after"] = frame_after
    return result


def _write_zst(path: Path, records: list[dict[str, object]]) -> None:
    raw = b"".join(
        (json.dumps(record, separators=(",", ":")) + "\n").encode()
        for record in records
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_compress(raw))


def _write_fixture(data_dir: Path, *, valid_session: str = "true") -> None:
    feed_path = data_dir / "val" / "events_synthetic-series_grid.jsonl.zst"
    supplement_path = (
        data_dir / "val-ability-supplements" / "synthetic-series.jsonl.zst"
    )
    (data_dir / "val").mkdir(parents=True)
    (data_dir / "meta").mkdir()

    with (data_dir / "val" / "series.csv").open(
        "w", encoding="utf-8", newline=""
    ) as stream:
        writer = csv.DictWriter(
            stream, fieldnames=["series_id", "file", "ability_supplement"]
        )
        writer.writeheader()
        writer.writerow(
            {
                "series_id": SERIES_ID,
                "file": "val/events_synthetic-series_grid.jsonl.zst",
                "ability_supplement": (
                    "val-ability-supplements/synthetic-series.jsonl.zst"
                ),
            }
        )

    with (data_dir / "meta" / "games.csv").open(
        "w", encoding="utf-8", newline=""
    ) as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=[
                "title",
                "series_id",
                "game_id",
                "map",
                "finished",
                "session_valid",
            ],
        )
        writer.writeheader()
        writer.writerow(
            {
                "title": "val",
                "series_id": SERIES_ID,
                "game_id": GAME_ONE,
                "map": "Synthetic Haven",
                "finished": "true",
                "session_valid": valid_session,
            }
        )
        writer.writerow(
            {
                "title": "val",
                "series_id": SERIES_ID,
                "game_id": GAME_TWO,
                "map": "Synthetic Ascent",
                "finished": "true",
                "session_valid": "true",
            }
        )

    bounds = {"minX": 0, "maxX": 100, "minY": 0, "maxY": 100}
    envelopes = [
        _envelope(0, _event("grid-started-feed", "feed-start")),
        _envelope(
            0,
            _event(
                "series-started-game",
                "start-game-one",
                actor_type="series",
                target_type="game",
                target_id=GAME_ONE,
            ),
        ),
        _envelope(
            1,
            _event(
                "player-damaged-player",
                "before-first-round",
                actor_id=PLAYER_TWO,
                actor_state={"position": {"x": 20, "y": 20}},
            ),
        ),
        _envelope(
            2,
            _event(
                "game-started-round",
                "start-round-one",
                actor_type="game",
                actor_id=GAME_ONE,
                target_type="round",
                target_id=ROUND_ONE,
            ),
        ),
        _envelope(
            3,
            _event(
                "player-damaged-player",
                "snapshot-round-one",
                state=_state(
                    _game(
                        GAME_ONE,
                        [
                            _player(PLAYER_ONE, {"x": 10, "y": 10}),
                            _player(PLAYER_TWO, {"x": 101, "y": 10}),
                        ],
                        bounds=bounds,
                    )
                ),
                full=True,
                actor_state={"position": {"x": 10, "y": 10}},
                target_type="player",
                target_id=PLAYER_ONE,
                target_state={"position": {"x": 10, "y": 10}},
            ),
            _event("player-used-ability", "ability-one"),
        ),
        _envelope(
            4,
            _event(
                "player-damaged-player",
                "delta-round-one",
                delta=_state(
                    _game(GAME_ONE, [_player(PLAYER_ONE, {"x": 11, "y": 10})])
                ),
                full=False,
                actor_delta={"position": {"x": 11, "y": 10}},
            ),
            _event("player-used-ability", "ability-two"),
        ),
        _envelope(
            5,
            _event(
                "game-ended-round",
                "end-round-one",
                actor_type="game",
                actor_id=GAME_ONE,
                target_type="round",
                target_id=ROUND_ONE,
            ),
        ),
        _envelope(
            10,
            _event(
                "game-started-round",
                "start-round-two",
                actor_type="game",
                actor_id=GAME_ONE,
                target_type="round",
                target_id=ROUND_TWO,
            ),
        ),
        _envelope(
            11,
            _event(
                "player-damaged-player",
                "position-round-two-a",
                actor_state={"position": {"x": 13, "y": 10}},
            ),
        ),
        _envelope(
            13,
            _event(
                "player-damaged-player",
                "position-round-two-b",
                actor_state={"position": {"x": 15, "y": 10}},
            ),
        ),
        _envelope(
            14,
            _event(
                "game-ended-round",
                "end-round-two",
                actor_type="game",
                actor_id=GAME_ONE,
                target_type="round",
                target_id=ROUND_TWO,
            ),
        ),
        _envelope(
            15,
            _event(
                "series-ended-game",
                "end-game-one",
                actor_type="series",
                target_type="game",
                target_id=GAME_ONE,
            ),
        ),
        _envelope(
            30,
            _event(
                "series-started-game",
                "start-game-two",
                actor_type="series",
                target_type="game",
                target_id=GAME_TWO,
            ),
        ),
        _envelope(
            31,
            _event(
                "game-started-round",
                "start-round-game-two",
                actor_type="game",
                actor_id=GAME_TWO,
                target_type="round",
                target_id=ROUND_GAME_TWO,
            ),
        ),
        _envelope(
            32,
            _event(
                "player-used-ability",
                "ability-other-game",
                actor_id=PLAYER_ONE,
                actor_state={"position": {"x": 30, "y": 30}},
                state=_state(
                    _game(GAME_ONE, [_player(PLAYER_ONE, {"x": 15, "y": 10})]),
                    _game(GAME_TWO, [_player(PLAYER_ONE, {"x": 30, "y": 30})]),
                ),
                full=True,
            ),
        ),
        _envelope(
            33,
            _event(
                "game-ended-round",
                "end-round-game-two",
                actor_type="game",
                actor_id=GAME_TWO,
                target_type="round",
                target_id=ROUND_GAME_TWO,
            ),
        ),
        _envelope(
            34,
            _event(
                "series-ended-game",
                "end-game-two",
                actor_type="series",
                target_type="game",
                target_id=GAME_TWO,
            ),
        ),
        _envelope(35, _event("grid-ended-feed", "feed-end")),
    ]
    _write_zst(feed_path, envelopes)

    supplement = [
        _record(
            GAME_ONE,
            event_id="ability-one",
            quality="ok",
            position={"x": 10, "y": 10, "z": 1},
            frame_before={"offset_ms": -40},
            frame_after={"offset_ms": 40},
        ),
        _record(GAME_ONE, event_id="unknown-event", quality="gap_exceeded"),
        _record(
            GAME_ONE,
            event_id="ability-one",
            player_id=PLAYER_TWO,
            quality="missing_after",
            position={"x": 11, "y": 11, "z": 2},
            frame_before={"offset_ms": -20},
        ),
        _record(
            GAME_ONE,
            event_id=None,
            quality="missing_before",
            in_grid=False,
            position={"x": 12, "y": 12},
            frame_after={"offset_ms": 30},
        ),
        _record(GAME_ONE, event_id="ability-other-game", quality="missing_both"),
        _record(GAME_ONE, event_id=None, quality=_ABSENT, in_grid=None),
        _record(GAME_ONE, event_id=None, quality="not-documented"),
        _record(GAME_TWO, event_id="ability-other-game"),
        _record(GAME_ONE, event_id="ability-two", player_id=PLAYER_ONE),
    ]
    _write_zst(supplement_path, supplement)


class AuditGridDataTests(unittest.TestCase):
    def test_help_exits_before_reading_data_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            missing_root = Path(temporary) / "not-created"
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                with self.assertRaises(SystemExit) as result:
                    audit_grid_data.main(["--data-dir", str(missing_root), "--help"])
        self.assertEqual(result.exception.code, 0)
        self.assertIn("usage:", output.getvalue().lower())
        self.assertIn("--series-id", output.getvalue())
        self.assertIn("--game-id", output.getvalue())
        self.assertFalse(missing_root.exists())

    def test_cli_uses_environment_default_and_explicit_arguments(self) -> None:
        with patch.dict(os.environ, {"STL_DATA_DIR": "C:\\synthetic\\grid"}):
            args = audit_grid_data.build_parser().parse_args([])
        self.assertEqual(args.data_dir, Path("C:\\synthetic\\grid"))
        self.assertEqual(args.series_id, audit_grid_data.DEFAULT_SERIES_ID)
        self.assertEqual(args.game_id, audit_grid_data.DEFAULT_GAME_ID)

        args = audit_grid_data.build_parser().parse_args(
            [
                "--data-dir",
                "C:\\other\\grid",
                "--series-id",
                SERIES_ID,
                "--game-id",
                GAME_ONE,
            ]
        )
        self.assertEqual(args.data_dir, Path("C:\\other\\grid"))
        self.assertEqual(args.series_id, SERIES_ID)
        self.assertEqual(args.game_id, GAME_ONE)

    def test_round_scoped_sources_deduplication_and_player_coverage(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary)
            _write_fixture(data_dir)
            output = io.StringIO()
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("STL_DATA_DIR", None)
                with contextlib.redirect_stdout(output):
                    result = audit_grid_data.main(
                        [
                            "--data-dir",
                            str(data_dir),
                            "--series-id",
                            SERIES_ID,
                            "--game-id",
                            GAME_ONE,
                        ]
                    )

        report = output.getvalue()
        self.assertEqual(result, 0)
        for expected in (
            "Selected map: Synthetic Haven",
            "seriesState: fields=2; valid x/y=2; unique player/timestamps=2",
            "seriesStateDelta: fields=1; valid x/y=1; unique player/timestamps=1",
            "actor.state: fields=4; valid x/y=4; unique player/timestamps=4",
            "target.state: fields=1; valid x/y=1; unique player/timestamps=1",
            "actor.stateDelta: fields=1; valid x/y=1; unique player/timestamps=1",
            "target.stateDelta: no position fields observed",
            "Unique valid player/timestamp keys: 6",
            "Distinct anonymized players with valid positions: 2",
            "Within same round: n=2, min=1.000, median=1.500, P90=1.900, "
            "P95=1.950, max=2.000 seconds",
            "Cross-round: n=1, min=7.000",
            "Cross-game: n=1, min=19.000",
            "Round/game context unknown: n=1, min=2.000",
            "Unsegmented selected-game intervals (prior comparison): n=4",
            "Explicit selected-game rounds: 2; inventory complete",
            "Total valid x/y fields: 9",
            "Valid x/y fields with player ID and timestamp: 9",
            "Repeated occurrences within the same source: 0",
            "Repeated occurrences across sources: 3",
            "Player/timestamp keys with identical coordinates across sources: 2",
            "Player/timestamp keys with conflicting coordinates: 0",
            "Reconciliation: valid fields = keyed fields + missing identity + missing timestamp: PASS",
            "Reconciliation: keyed fields = unique keys + same-source repeats + cross-source repeats: PASS",
            "Distinct timestamps containing valid player positions: 5",
            "Timestamps containing exactly ten players: 0",
            "Timestamps containing fewer than ten players: 5",
            "Players-per-timestamp distribution: 1 player(s)=4, 2 player(s)=1",
            "Unique timestamps per anonymized player: Player 1=4, Player 2=2",
            "Player 1 | 4 | 4 | 2 | 0 | 2",
            "Player 2 | 2 | 2 | 1 | 1 | 0",
            "Compared consecutive same-round intervals (<= 5s): 2; changed=2; unchanged=0",
            "Excluded intervals: >5s=0; missing context=1; round boundary=1; "
            "game boundary=0; conflicting coordinates=0",
            "Rounds containing at least one valid position observation",
            "Round | compared | changed | unchanged",
            "Round 1 | 1 | 1 | 0",
            "Round 2 | 1 | 1 | 0",
            "Unique selected-game positions inside/outside inclusive bounds: 5/1 "
            "(16.67% outside)",
            "Position fields in non-active/unattributed game-state entries excluded: "
            "1 (1 valid x/y)",
            "Coordinate orientation still requires visual calibration.",
            "Bounds describe playable extents, not actual map wall geometry.",
            "Round-boundary markers missing IDs: starts=0; ends=0",
            "Quality distribution: ok: 2, gap_exceeded: 1, missing_after: 1, "
            "missing_before: 1, missing_both: 1, missing: 1, unrecognized: 1",
            "Records joined unambiguously to selected-game ability events: 3",
            "IDs found only on another game: 1",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, report)
        self.assertNotIn(PLAYER_ONE, report)
        self.assertNotIn(PLAYER_TWO, report)
        self.assertNotIn(ROUND_ONE, report)
        self.assertNotIn("ability-one", report)
        self.assertNotIn("snapshot-round-one", report)
        self.assertNotIn("synthetic-ability", report)
        self.assertNotIn("x=0..100", report)
        self.assertNotIn("y=0..100", report)

    def test_incomplete_round_inventory_does_not_claim_zero_missing_rounds(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary)
            _write_fixture(data_dir, valid_session="false")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                audit_grid_data.main(
                    [
                        "--data-dir",
                        str(data_dir),
                        "--series-id",
                        SERIES_ID,
                        "--game-id",
                        GAME_ONE,
                    ]
                )
        report = output.getvalue()
        self.assertIn("inventory incomplete/unverified", report)
        self.assertIn("rounds without reliable position |", report)
        self.assertIn("No-observation round counts are unavailable", report)

    def test_synchronized_and_unequal_timestamp_distributions(self) -> None:
        players = [f"synthetic-player-{index}" for index in range(10)]
        keys = {
            (player_id, 1.0)
            for player_id in players
        } | {
            (player_id, 2.0)
            for player_id in players
        } | {
            (player_id, 3.0)
            for player_id in players[:9]
        } | {(players[0], 4.0)}

        distribution, per_player, unique_timestamps = (
            audit_grid_data._timestamp_distribution(keys)
        )

        self.assertEqual(unique_timestamps, 4)
        self.assertEqual(distribution, {10: 2, 9: 1, 1: 1})
        self.assertEqual(per_player[players[0]], 4)
        self.assertEqual(per_player[players[9]], 2)

    def test_position_field_accounting_reconciles_repeats_and_missing_data(self) -> None:
        stats = audit_grid_data.PositionStats()

        def record(
            source: str,
            player_id: str | None,
            timestamp: float | None,
            position: object,
        ) -> None:
            audit_grid_data._record_position(
                source=source,
                player_id=player_id,
                position=position,
                field_present=True,
                full_snapshot_missing=False,
                game_id=GAME_ONE,
                round_id=ROUND_ONE,
                timestamp=timestamp,
                selected_game_id=GAME_ONE,
                stats=stats,
            )

        record("seriesState", PLAYER_ONE, 1.0, {"x": 10, "y": 20})
        record("seriesState", PLAYER_ONE, 1.0, {"x": 10, "y": 20})
        record("actor.state", PLAYER_ONE, 1.0, {"x": 10, "y": 20})
        record("seriesState", None, 2.0, {"x": 1, "y": 2})
        record("actor.state", PLAYER_TWO, None, {"x": 3, "y": 4})
        record("target.state", PLAYER_TWO, 3.0, {"x": "invalid", "y": 5})

        accounting = audit_grid_data._position_field_accounting(stats)

        self.assertEqual(accounting["valid_fields"], 5)
        self.assertEqual(accounting["keyed_fields"], 3)
        self.assertEqual(accounting["missing_player_id"], 1)
        self.assertEqual(accounting["missing_timestamp"], 1)
        self.assertEqual(accounting["unique_keys"], 1)
        self.assertEqual(accounting["same_source_repeats"], 1)
        self.assertEqual(accounting["cross_source_repeats"], 1)
        self.assertEqual(accounting["identical_cross_source_keys"], 1)
        self.assertEqual(accounting["conflicting_coordinate_keys"], 0)
        self.assertEqual(stats.invalid_values, 1)
        self.assertTrue(accounting["fields_reconcile"])
        self.assertTrue(accounting["keys_reconcile"])

    def test_conflicting_coordinates_are_a_key_level_conflict(self) -> None:
        stats = audit_grid_data.PositionStats()
        for source, coordinates in (
            ("seriesState", {"x": 10, "y": 20}),
            ("actor.state", {"x": 11, "y": 20}),
        ):
            audit_grid_data._record_position(
                source=source,
                player_id=PLAYER_ONE,
                position=coordinates,
                field_present=True,
                full_snapshot_missing=False,
                game_id=GAME_ONE,
                round_id=ROUND_ONE,
                timestamp=1.0,
                selected_game_id=GAME_ONE,
                stats=stats,
            )

        accounting = audit_grid_data._position_field_accounting(stats)
        self.assertEqual(accounting["conflicting_coordinate_keys"], 1)
        self.assertEqual(accounting["identical_cross_source_keys"], 0)
        self.assertTrue(accounting["keys_reconcile"])

    def test_coordinate_changes_respect_gap_and_context_boundaries(self) -> None:
        def observation(
            x: float,
            y: float,
            game_id: str | None,
            round_id: str | None,
            *,
            conflict: bool = False,
        ) -> audit_grid_data.PositionObservation:
            return audit_grid_data.PositionObservation(
                coordinates=None if conflict else (x, y),
                game_id=game_id,
                round_id=round_id,
                coordinate_conflict=conflict,
            )

        observations = {
            (PLAYER_ONE, 0.0): observation(1, 1, GAME_ONE, ROUND_ONE),
            (PLAYER_ONE, 2.0): observation(1, 1, GAME_ONE, ROUND_ONE),
            (PLAYER_ONE, 5.0): observation(2, 1, GAME_ONE, ROUND_ONE),
            (PLAYER_ONE, 10.0): observation(3, 1, GAME_ONE, ROUND_ONE),
            (PLAYER_ONE, 16.0): observation(4, 1, GAME_ONE, ROUND_ONE),
            (PLAYER_ONE, 18.0): observation(5, 1, GAME_ONE, ROUND_TWO),
            (PLAYER_ONE, 20.0): observation(
                6, 1, GAME_ONE, ROUND_TWO, conflict=True
            ),
            (PLAYER_ONE, 22.0): observation(7, 1, GAME_ONE, None),
            (PLAYER_ONE, 24.0): observation(8, 1, GAME_ONE, None),
            (PLAYER_ONE, 26.0): observation(9, 1, GAME_TWO, ROUND_GAME_TWO),
            (PLAYER_ONE, 28.0): observation(10, 1, GAME_TWO, ROUND_GAME_TWO),
        }

        changes = audit_grid_data._build_coordinate_change_stats(
            observations, set()
        )

        self.assertEqual(changes.totals["unchanged"], 1)
        self.assertEqual(changes.totals["changed"], 3)
        self.assertEqual(changes.totals["excluded_large_gap"], 1)
        self.assertEqual(changes.totals["excluded_round_boundary"], 1)
        self.assertEqual(changes.totals["excluded_coordinate_conflict"], 1)
        self.assertEqual(changes.totals["excluded_missing_context"], 2)
        self.assertEqual(changes.totals["excluded_game_boundary"], 1)
        self.assertEqual(changes.by_player[PLAYER_ONE]["changed"], 3)
        self.assertEqual(changes.by_player[PLAYER_ONE]["unchanged"], 1)
        self.assertEqual(changes.by_round[ROUND_ONE]["compared"], 3)
        self.assertEqual(changes.by_round[ROUND_GAME_TWO]["changed"], 1)

    def test_bounds_and_position_values_are_validated_without_defaults(self) -> None:
        self.assertEqual(
            audit_grid_data._bound_range(
                {"x": {"min": 0, "max": 10}, "y": {"min": -5, "max": 5}}
            ),
            (0.0, 10.0, -5.0, 5.0),
        )
        self.assertIsNone(audit_grid_data._bound_range({"north": 10, "south": -10}))
        self.assertIsNone(audit_grid_data._xy({"x": 0, "y": "unknown"}))
        self.assertIsNone(audit_grid_data._xyz({"x": 1, "y": 2}))


if __name__ == "__main__":
    unittest.main()
