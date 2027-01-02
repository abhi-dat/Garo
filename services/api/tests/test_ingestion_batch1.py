"""Synthetic-only tests for catalog, streaming, sessions, and normalization."""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
import zstandard

from app.ingestion.catalog import CatalogError, resolve_catalog
from app.ingestion.grid_reader import EnvelopeDiagnostic, EnvelopeRecord, read_envelopes
from app.ingestion.ledger import DuplicateReversalLedger
from app.ingestion.normalizer import normalize_event
from app.ingestion.session_tracker import SessionTracker


SERIES_ID = "synthetic-series"
GAME_ID = "synthetic-game"


def _compress_jsonl(path: Path, records: list[object]) -> None:
    raw = b"".join(
        (json.dumps(record, separators=(",", ":")) + "\n").encode("utf-8")
        for record in records
    )
    path.write_bytes(zstandard.ZstdCompressor().compress(raw))


def _catalog_fixture(root: Path) -> None:
    (root / "val").mkdir(parents=True)
    (root / "meta").mkdir()
    with (root / "val" / "series.csv").open(
        "w", encoding="utf-8", newline=""
    ) as stream:
        writer = csv.DictWriter(
            stream, fieldnames=["series_id", "file", "ability_supplement"]
        )
        writer.writeheader()
        writer.writerow(
            {
                "series_id": SERIES_ID,
                "file": "val/feed.jsonl.zst",
                "ability_supplement": "val/ability.jsonl.zst",
            }
        )
    with (root / "meta" / "games.csv").open(
        "w", encoding="utf-8", newline=""
    ) as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=["title", "series_id", "game_id", "map", "session"],
        )
        writer.writeheader()
        writer.writerow(
            {
                "title": "val",
                "series_id": SERIES_ID,
                "game_id": GAME_ID,
                "map": "Synthetic Map",
                "session": "1",
            }
        )
    (root / "val" / "feed.jsonl.zst").write_bytes(
        zstandard.ZstdCompressor().compress(b"")
    )
    (root / "val" / "ability.jsonl.zst").write_bytes(
        zstandard.ZstdCompressor().compress(b"")
    )


def _envelope(
    *,
    line_number: int,
    sequence: int | None,
    timestamp: str = "2027-01-01T12:00:00Z",
    events: list[dict[str, object]] | None = None,
) -> EnvelopeRecord:
    parsed_timestamp = None
    if timestamp:
        parsed_timestamp = datetime.fromisoformat(
            timestamp.replace("Z", "+00:00")
        ).astimezone(timezone.utc)
    return EnvelopeRecord(
        envelope_id=f"synthetic-envelope-{line_number}",
        correlation_id="synthetic-correlation",
        occurred_at=parsed_timestamp,
        sequence_number=sequence,
        series_id=SERIES_ID,
        events=tuple(events or []),
        line_number=line_number,
    )


def test_catalog_resolves_declared_paths(tmp_path: Path) -> None:
    _catalog_fixture(tmp_path)

    resolution = resolve_catalog(tmp_path, SERIES_ID, GAME_ID)

    assert resolution.feed_path.name == "feed.jsonl.zst"
    assert resolution.supplement_path is not None
    assert resolution.supplement_path.name == "ability.jsonl.zst"
    assert resolution.map_names == ("Synthetic Map",)


@pytest.mark.parametrize(
    "declared",
    ["../outside/feed.zst", "/outside/feed.zst", "C:\\outside\\feed.zst"],
)
def test_catalog_rejects_traversal_and_external_paths(
    tmp_path: Path, declared: str
) -> None:
    _catalog_fixture(tmp_path)
    series_path = tmp_path / "val" / "series.csv"
    with series_path.open("r", encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    rows[0]["file"] = declared
    with series_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=["series_id", "file", "ability_supplement"]
        )
        writer.writeheader()
        writer.writerows(rows)

    with pytest.raises(CatalogError):
        resolve_catalog(tmp_path, SERIES_ID, GAME_ID)


def test_catalog_rejects_duplicate_series_rows(tmp_path: Path) -> None:
    _catalog_fixture(tmp_path)
    series_path = tmp_path / "val" / "series.csv"
    with series_path.open("a", encoding="utf-8", newline="") as stream:
        stream.write(f"{SERIES_ID},val/feed.jsonl.zst,val/ability.jsonl.zst\n")

    with pytest.raises(CatalogError):
        resolve_catalog(tmp_path, SERIES_ID, GAME_ID)


def test_catalog_rejects_conflicting_game_metadata(tmp_path: Path) -> None:
    _catalog_fixture(tmp_path)
    games_path = tmp_path / "meta" / "games.csv"
    with games_path.open("a", encoding="utf-8", newline="") as stream:
        stream.write(
            f"val,{SERIES_ID},{GAME_ID},Other Synthetic Map,1\n"
        )

    with pytest.raises(CatalogError):
        resolve_catalog(tmp_path, SERIES_ID, GAME_ID)


def test_catalog_rejects_symlink_outside_root(tmp_path: Path) -> None:
    _catalog_fixture(tmp_path)
    outside = tmp_path.parent / "synthetic-outside-feed.zst"
    outside.write_bytes(zstandard.ZstdCompressor().compress(b""))
    feed_link = tmp_path / "val" / "feed-link.jsonl.zst"
    try:
        feed_link.symlink_to(outside)
    except (NotImplementedError, OSError):
        pytest.skip("Symlinks unavailable")

    series_path = tmp_path / "val" / "series.csv"
    with series_path.open("r", encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    rows[0]["file"] = "val/feed-link.jsonl.zst"
    with series_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=["series_id", "file", "ability_supplement"]
        )
        writer.writeheader()
        writer.writerows(rows)

    with pytest.raises(CatalogError):
        resolve_catalog(tmp_path, SERIES_ID, GAME_ID)


def test_catalog_rejects_missing_optional_supplement(tmp_path: Path) -> None:
    _catalog_fixture(tmp_path)
    series_path = tmp_path / "val" / "series.csv"
    (tmp_path / "val" / "ability.jsonl.zst").unlink()
    with series_path.open("r", encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    with series_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=["series_id", "file", "ability_supplement"]
        )
        writer.writeheader()
        rows[0]["ability_supplement"] = "val/missing.jsonl.zst"
        writer.writerows(rows)

    resolution = resolve_catalog(tmp_path, SERIES_ID, GAME_ID)
    assert resolution.supplement_path is None


def test_stream_reader_handles_multiple_events_and_malformed_lines(tmp_path: Path) -> None:
    feed = tmp_path / "feed.jsonl.zst"
    first = {
        "id": "synthetic-envelope-1",
        "correlationId": "synthetic-correlation",
        "occurredAt": "2027-01-01T12:00:00Z",
        "seriesId": SERIES_ID,
        "sequenceNumber": 1,
        "events": [
            {"id": "synthetic-event-1", "type": "player-killed-player"},
            {"id": "synthetic-event-2", "type": "player-used-ability"},
        ],
    }
    second = [1, 2, 3]
    raw = (
        json.dumps(first, separators=(",", ":")) + "\n"
        + "{not-json\n"
        + json.dumps(second, separators=(",", ":")) + "\n"
    ).encode("utf-8")
    feed.write_bytes(zstandard.ZstdCompressor().compress(raw))

    results = list(read_envelopes(feed))

    envelope = next(item for item in results if isinstance(item, EnvelopeRecord))
    assert envelope.envelope_id == "synthetic-envelope-1"
    assert envelope.correlation_id == "synthetic-correlation"
    assert len(envelope.events) == 2
    assert envelope.occurred_at is not None
    codes = {
        item.code
        for item in results
        if isinstance(item, EnvelopeDiagnostic)
    }
    assert "malformed_json" in codes
    assert "invalid_envelope" in codes


def test_stream_reader_reports_invalid_envelope_fields(tmp_path: Path) -> None:
    feed = tmp_path / "invalid.jsonl.zst"
    raw = (
        json.dumps(
            {
                "id": "synthetic-envelope",
                "occurredAt": "not-a-timestamp",
                "sequenceNumber": -1,
                "events": "not-an-array",
            }
        )
        + "\n"
    ).encode("utf-8")
    feed.write_bytes(zstandard.ZstdCompressor().compress(raw))

    result = list(read_envelopes(feed))[0]

    assert isinstance(result, EnvelopeRecord)
    assert result.occurred_at is None
    assert result.sequence_number is None
    assert {item.code for item in result.diagnostics} == {
        "invalid_timestamp",
        "invalid_sequence",
        "invalid_events",
    }


def test_session_boundaries_create_two_sessions() -> None:
    tracker = SessionTracker(SERIES_ID, ("1", "2"))
    start_one = _envelope(
        line_number=1,
        sequence=1,
        events=[{"id": "synthetic-start-one", "type": "grid-started-feed"}],
    )
    end_one = _envelope(
        line_number=2,
        sequence=100,
        events=[{"id": "synthetic-end-one", "type": "grid-ended-feed"}],
    )
    start_two = _envelope(
        line_number=3,
        sequence=1,
        events=[{"id": "synthetic-start-two", "type": "grid-started-feed"}],
    )

    first = tracker.process(start_one)
    first_end = tracker.process(end_one)
    second = tracker.process(start_two)

    assert first.status == "confirmed"
    assert first.metadata_session == "1"
    assert first_end.status == "confirmed"
    assert second.status == "confirmed"
    assert second.metadata_session == "2"
    assert first.session_key != second.session_key


def test_sequence_reset_without_feed_start_is_diagnostic() -> None:
    tracker = SessionTracker(SERIES_ID)
    tracker.process(_envelope(line_number=1, sequence=10))
    tracker.process(_envelope(line_number=2, sequence=2))

    codes = {diagnostic.code for diagnostic in tracker.diagnostics}
    assert "sequence_reset_without_boundary" in codes


def test_sequence_reset_with_feed_start_is_session_local() -> None:
    tracker = SessionTracker(SERIES_ID)
    tracker.process(
        _envelope(
            line_number=1,
            sequence=1,
            events=[{"id": "synthetic-start", "type": "grid-started-feed"}],
        )
    )
    tracker.process(_envelope(line_number=2, sequence=10))
    tracker.process(_envelope(line_number=3, sequence=2))

    codes = {diagnostic.code for diagnostic in tracker.diagnostics}
    assert "sequence_reset_without_boundary" in codes


def test_timestamp_gap_alone_does_not_create_session() -> None:
    tracker = SessionTracker(SERIES_ID)
    first = tracker.process(
        _envelope(line_number=1, sequence=1, timestamp="2027-01-01T12:00:00Z")
    )
    second = tracker.process(
        _envelope(
            line_number=2,
            sequence=2,
            timestamp="2027-01-03T12:00:00Z",
        )
    )

    assert first.session_key is None
    assert second.session_key is None
    assert not any(
        diagnostic.code == "session_created_by_timestamp"
        for diagnostic in tracker.diagnostics
    )


def test_missing_and_nested_feed_boundaries_are_ambiguous() -> None:
    tracker = SessionTracker(SERIES_ID)
    start = _envelope(
        line_number=1,
        sequence=1,
        events=[{"id": "synthetic-start", "type": "grid-started-feed"}],
    )
    nested = _envelope(
        line_number=2,
        sequence=2,
        events=[{"id": "synthetic-nested", "type": "grid-started-feed"}],
    )
    unmatched_end = _envelope(
        line_number=3,
        sequence=3,
        events=[{"id": "synthetic-end", "type": "grid-ended-feed"}],
    )

    assert tracker.process(start).status == "confirmed"
    nested_context = tracker.process(nested)
    assert nested_context.status == "ambiguous"
    end_context = tracker.process(
        _envelope(
            line_number=4,
            sequence=4,
            events=[{"id": "synthetic-other-end", "type": "grid-ended-feed"}],
        )
    )
    assert end_context.status == "confirmed"

    unmatched_tracker = SessionTracker(SERIES_ID)
    unmatched_context = unmatched_tracker.process(
        _envelope(
            line_number=1,
            sequence=1,
            events=[{"id": "synthetic-unmatched-end", "type": "grid-ended-feed"}],
        )
    )
    assert unmatched_context.status == "ambiguous"


def test_normalizer_preserves_source_event_and_explicit_attribution() -> None:
    envelope = _envelope(
        line_number=3,
        sequence=40,
        events=[
            {
                "id": "synthetic-event",
                "type": "player-used-ability",
                "action": "used",
                "actor": {"type": "player", "id": "synthetic-player"},
                "target": {"type": "ability", "id": "synthetic-ability"},
                "seriesState": {
                    "id": SERIES_ID,
                    "games": [{"id": GAME_ID, "teams": []}],
                },
                "includesFullState": False,
            }
        ],
    )
    session = SessionTracker(SERIES_ID).process(envelope)

    outcome = normalize_event(
        envelope,
        envelope.events[0],
        event_index=0,
        session=session,
        fallback_series_id=SERIES_ID,
    )

    assert outcome.event is not None
    assert outcome.event.event_id == "synthetic-event"
    assert outcome.event.source.envelope_id == "synthetic-envelope-3"
    assert outcome.event.source.sequence_number == 40
    assert outcome.event.source.event_index == 0
    assert outcome.event.actor is not None
    assert outcome.event.actor.source_id == "synthetic-player"
    assert outcome.event.game_id == GAME_ID
    assert outcome.event.attribution_status == "explicit"
    assert outcome.event.state_patch is not None
    assert outcome.event.state_patch.full_snapshot is False
    assert outcome.event.state_patch_source == "series_state"


def test_normalizer_preserves_delta_source_and_malformed_collection_scope() -> None:
    envelope = _envelope(
        line_number=4,
        sequence=41,
        events=[
            {
                "id": "synthetic-delta",
                "type": "series-updated-game",
                "seriesStateDelta": {
                    "games": [
                        {
                            "id": GAME_ID,
                            "teams": [{"id": "synthetic-team", "players": [{"name": "missing-id"}]}],
                        }
                    ]
                },
            }
        ],
    )
    session = SessionTracker(SERIES_ID).process(envelope)

    outcome = normalize_event(
        envelope,
        envelope.events[0],
        event_index=0,
        session=session,
        fallback_series_id=SERIES_ID,
    )

    assert outcome.event is not None
    assert outcome.event.state_patch_source == "series_state_delta"
    assert outcome.event.state_patch is not None
    assert outcome.event.state_patch.patch_source == "series_state_delta"
    assert outcome.event.state_patch.incomplete_scopes == (
        f"games/{GAME_ID}/teams/synthetic-team/players",
    )


def test_normalizer_marks_unsupported_delta_operation_scope() -> None:
    envelope = _envelope(
        line_number=5,
        sequence=42,
        events=[
            {
                "id": "synthetic-unsupported-delta",
                "type": "series-updated-game",
                "seriesStateDelta": {
                    "games": [
                        {
                            "id": GAME_ID,
                            "operation": "delete",
                            "teams": [],
                        }
                    ]
                },
            }
        ],
    )
    session = SessionTracker(SERIES_ID).process(envelope)

    outcome = normalize_event(
        envelope,
        envelope.events[0],
        event_index=0,
        session=session,
        fallback_series_id=SERIES_ID,
    )

    assert outcome.event is not None
    assert outcome.event.state_patch is not None
    assert outcome.event.state_patch.incomplete_scopes == (f"games/{GAME_ID}",)


def test_normalizer_marks_missing_timestamp_and_unsupported_variant() -> None:
    envelope = EnvelopeRecord(
        envelope_id="synthetic-envelope",
        correlation_id=None,
        occurred_at=None,
        sequence_number=None,
        series_id=SERIES_ID,
        events=(),
        line_number=1,
    )
    session = type("SyntheticSession", (), {
        "session_key": None,
        "session_ordinal": None,
        "status": "unknown",
    })()

    outcome = normalize_event(
        envelope,
        {"id": "synthetic-bad-event", "type": "unknown"},
        event_index=0,
        session=session,
        fallback_series_id=SERIES_ID,
    )

    assert outcome.event is None
    codes = {diagnostic.code for diagnostic in outcome.diagnostics}
    assert "missing_event_timestamp" in codes


def test_normalizer_preserves_reversal_without_applying_it() -> None:
    envelope = _envelope(
        line_number=1,
        sequence=10,
        events=[
            {
                "id": "synthetic-reversal",
                "type": "series-!started-game",
                "target": {"type": "game", "id": GAME_ID},
                "reversedEventId": "synthetic-original-start",
            }
        ],
    )

    outcome = normalize_event(
        envelope,
        envelope.events[0],
        event_index=0,
        session=type("SyntheticSession", (), {
            "session_key": "synthetic-session",
            "session_ordinal": 1,
            "status": "confirmed",
        })(),
        fallback_series_id=SERIES_ID,
    )

    assert outcome.event is not None
    assert outcome.event.reversal_of_event_id == "synthetic-original-start"
    assert outcome.event.reversal_status == "supported"


def test_duplicate_ledger_ignores_identical_and_quarantines_conflicting() -> None:
    ledger = DuplicateReversalLedger()
    envelope = _envelope(
        line_number=1,
        sequence=1,
        events=[{"id": "synthetic-duplicate", "type": "player-used-ability"}],
    )
    session = type("SyntheticSession", (), {
        "session_key": "synthetic-session",
        "session_ordinal": 1,
        "status": "confirmed",
    })()

    first_outcome = normalize_event(
        envelope, envelope.events[0], 0, session, SERIES_ID
    )
    first = ledger.submit(first_outcome.event)
    assert first.status == "first"

    identical_outcome = normalize_event(
        envelope, envelope.events[0], 0, session, SERIES_ID
    )
    identical = ledger.submit(identical_outcome.event)
    assert identical.status == "identical"
    assert ledger.identical_duplicate_count == 1

    conflicting_envelope = _envelope(
        line_number=2,
        sequence=2,
        events=[
            {
                "id": "synthetic-duplicate",
                "type": "player-killed-player",
            }
        ],
    )
    conflicting_outcome = normalize_event(
        conflicting_envelope,
        conflicting_envelope.events[0],
        0,
        session,
        SERIES_ID,
    )
    conflicting = ledger.submit(conflicting_outcome.event)

    assert conflicting.status == "conflicting"
    assert conflicting.diagnostic is not None


def test_duplicate_ids_in_different_sessions_are_not_duplicates() -> None:
    ledger = DuplicateReversalLedger()

    for session_key in ("synthetic-session-1", "synthetic-session-2"):
        envelope = _envelope(
            line_number=1,
            sequence=1,
            events=[{"id": "synthetic-same-id", "type": "player-used-ability"}],
        )
        session = type("SyntheticSession", (), {
            "session_key": session_key,
            "session_ordinal": int(session_key[-1]),
            "status": "confirmed",
        })()
        outcome = normalize_event(
            envelope, envelope.events[0], 0, session, SERIES_ID
        )
        result = ledger.submit(outcome.event)
        assert result.status == "first"

    assert ledger.identical_duplicate_count == 0


def test_reversal_without_target_is_ambiguous_and_preserved() -> None:
    envelope = _envelope(
        line_number=1,
        sequence=5,
        events=[
            {
                "id": "synthetic-ambiguous-reversal",
                "type": "series-!started-game",
            }
        ],
    )
    session = type("SyntheticSession", (), {
        "session_key": "synthetic-session",
        "session_ordinal": 1,
        "status": "confirmed",
    })()

    outcome = normalize_event(
        envelope,
        envelope.events[0],
        event_index=0,
        session=session,
        fallback_series_id=SERIES_ID,
    )

    assert outcome.event is not None
    assert outcome.event.reversal_status == "ambiguous"
    assert outcome.event.reversal_of_event_id is None
