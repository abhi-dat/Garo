"""Synthetic tests for the GRID match diagnostic; no GRID records are used."""

from __future__ import annotations

import contextlib
import csv
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import inspect_match


SERIES_ID = "synthetic-series"
GAME_ONE = "synthetic-game-one"
GAME_TWO = "synthetic-game-two"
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


def _event(
    event_type: str,
    *,
    target_type: str = "player",
    target_id: str = "synthetic-target",
    state: object = _ABSENT,
    full: object = False,
) -> dict[str, object]:
    """Create one synthetic event using the documented actor/action/target shape."""
    event: dict[str, object] = {
        "id": f"synthetic-event-{event_type}",
        "type": event_type,
        "actor": {
            "type": "series" if event_type.startswith("series-") else "player",
            "id": "synthetic-actor",
            "state": {"name": "SyntheticPlayerSecret"},
        },
        "action": "synthetic-action",
        "target": {"type": target_type, "id": target_id},
    }
    if state is not _ABSENT:
        event["seriesState"] = state
    if full is not _ABSENT:
        event["includesFullState"] = full
    return event


def _state(*game_ids: str) -> dict[str, object]:
    return {"games": [{"id": game_id} for game_id in game_ids]}


def _envelope(sequence: int, *events: dict[str, object]) -> dict[str, object]:
    return {
        "id": f"synthetic-envelope-{sequence}",
        "occurredAt": f"2026-01-01T00:00:{sequence:02d}.000Z",
        "seriesId": SERIES_ID,
        "sequenceNumber": sequence,
        "events": list(events),
    }


def _write_fixture(data_dir: Path) -> None:
    """Write compressed synthetic feed and minimal documented CSV metadata."""
    (data_dir / "val").mkdir(parents=True)
    (data_dir / "meta").mkdir()

    with (data_dir / "val" / "series.csv").open(
        "w", encoding="utf-8", newline=""
    ) as stream:
        writer = csv.DictWriter(stream, fieldnames=["series_id", "file"])
        writer.writeheader()
        writer.writerow(
            {
                "series_id": SERIES_ID,
                "file": "val/events_synthetic-series_grid.jsonl.zst",
            }
        )

    fields = [
        "title",
        "series_id",
        "game_id",
        "map",
        "finished",
        "session",
        "session_valid",
    ]
    with (data_dir / "meta" / "games.csv").open(
        "w", encoding="utf-8", newline=""
    ) as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for session, valid in (("1", "true"), ("2", "false")):
            writer.writerow(
                {
                    "title": "val",
                    "series_id": SERIES_ID,
                    "game_id": GAME_ONE,
                    "map": "Synthetic Haven",
                    "finished": "true",
                    "session": session,
                    "session_valid": valid,
                }
            )
        writer.writerow(
            {
                "title": "val",
                "series_id": SERIES_ID,
                "game_id": GAME_TWO,
                "map": "Synthetic Ascent",
                "finished": "false",
                "session": "1",
                "session_valid": "true",
            }
        )

    envelopes = [
        _envelope(1, _event("grid-started-feed", target_type="feed")),
        _envelope(
            2,
            _event(
                "series-started-game",
                target_type="game",
                target_id=GAME_ONE,
                state=_state(GAME_ONE),
                full=True,
            ),
        ),
        _envelope(
            3,
            _event("player-killed-player", state=_state(GAME_ONE), full=True),
            _event("player-used-ability", state=_state(GAME_ONE), full=False),
            _event("player-damaged-player", state=None, full=_ABSENT),
            _event("player-used-ability", state=_state(GAME_ONE), full="true"),
        ),
        _envelope(
            3,
            _event("player-damaged-player", state=_state(GAME_ONE)),
            _event(
                "player-used-ability",
                state=_state(GAME_TWO),
                full=True,
            ),
        ),
        _envelope(
            4,
            _event(
                "series-ended-game",
                target_type="game",
                target_id=GAME_ONE,
                state=_state(GAME_ONE),
                full=True,
            ),
        ),
        _envelope(
            5,
            _event(
                "series-started-game",
                target_type="game",
                target_id=GAME_TWO,
                state=_state(GAME_ONE, GAME_TWO),
                full=True,
            ),
            _event("player-killed-player", state=_state(GAME_ONE, GAME_TWO)),
        ),
        _envelope(6, _event("player-killed-player", state=_state(GAME_ONE, GAME_TWO))),
        _envelope(
            7,
            _event(
                "series-!started-game",
                target_type="game",
                target_id=GAME_TWO,
                state=_state(GAME_TWO),
            ),
        ),
        _envelope(8, _event("player-damaged-player", state=_state(GAME_ONE, GAME_TWO))),
        _envelope(9, _event("grid-ended-feed", target_type="feed")),
        _envelope(1, _event("grid-started-feed", target_type="feed")),
        _envelope(
            2,
            _event(
                "series-started-game",
                target_type="game",
                target_id=GAME_ONE,
                state=_state(GAME_ONE),
                full=True,
            ),
        ),
        _envelope(3, _event("player-damaged-player", state=_state(GAME_ONE))),
        _envelope(4, _event("grid-ended-feed", target_type="feed")),
    ]
    jsonl = b"".join(
        (inspect_match.json.dumps(envelope, separators=(",", ":")) + "\n").encode()
        for envelope in envelopes
    )
    jsonl += b"{malformed synthetic json}\n"
    compressed_path = data_dir / "val" / "events_synthetic-series_grid.jsonl.zst"
    compressed_path.write_bytes(_compress(jsonl))


class InspectorTests(unittest.TestCase):
    def test_help_exits_before_data_access(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            missing_data = Path(temporary) / "does-not-exist"
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                with self.assertRaises(SystemExit) as result:
                    inspect_match.main(["--data-dir", str(missing_data), "--help"])

        self.assertEqual(result.exception.code, 0)
        self.assertIn("usage:", output.getvalue().lower())
        self.assertIn("--data-dir", output.getvalue())
        self.assertIn("--series-id", output.getvalue())
        self.assertIn("--game-id", output.getvalue())
        self.assertFalse(missing_data.exists())

    def test_cli_defaults_and_explicit_overrides(self) -> None:
        with patch.dict(os.environ, {"STL_DATA_DIR": "C:\\synthetic\\grid"}):
            defaults = inspect_match.build_parser().parse_args([])
        self.assertEqual(defaults.data_dir, Path("C:\\synthetic\\grid"))
        self.assertEqual(defaults.series_id, inspect_match.DEFAULT_SERIES_ID)
        self.assertEqual(defaults.game_id, inspect_match.DEFAULT_GAME_ID)

        overridden = inspect_match.build_parser().parse_args(
            [
                "--data-dir",
                "C:\\custom\\grid",
                "--series-id",
                SERIES_ID,
                "--game-id",
                GAME_ONE,
            ]
        )
        self.assertEqual(overridden.data_dir, Path("C:\\custom\\grid"))
        self.assertEqual(overridden.series_id, SERIES_ID)
        self.assertEqual(overridden.game_id, GAME_ONE)

    def test_data_directory_is_required_without_environment_default(self) -> None:
        error = io.StringIO()
        with patch.dict(os.environ, {}, clear=True):
            with contextlib.redirect_stderr(error):
                with self.assertRaises(SystemExit) as result:
                    inspect_match.main([])

        self.assertEqual(result.exception.code, 2)
        self.assertIn("--data-dir is required", error.getvalue())

    def test_synthetic_stream_counts_states_transitions_and_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary)
            _write_fixture(data_dir)
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("STL_DATA_DIR", None)
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    result = inspect_match.main(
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
            "Total envelopes: 14",
            "Total individual events: 19",
            "Full states: 6",
            "partial states: 7",
            "unclassified states: 1",
            "Events missing seriesState: 5",
            "Events missing includesFullState: 1",
            "Events with invalid includesFullState: 1",
            "Duplicate envelope sequences: 1",
            "Out-of-order envelope sequences: 0",
            "Sequence ranges by observed feed segment: 1: 1-9, 2: 1-4",
            "Observed grid-started-feed markers: 2; grid-ended-feed markers: 2",
            "Feed sessions observed from start markers: 2",
            "Metadata session values: 1, 2",
            "Metadata session_valid values: false, true",
            "Map: Synthetic Haven",
            "Finished status: finished",
            "Events attributed to selected game: 9",
            "Events without reliable game attribution: 7",
            "Game attribution/state conflicts: 1",
            "Reversal events: 1",
            "Malformed JSON records: 1",
            "player-killed-player",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, report)
        self.assertNotIn("SyntheticPlayerSecret", report)
        self.assertNotIn(GAME_ONE, report)


if __name__ == "__main__":
    unittest.main()
