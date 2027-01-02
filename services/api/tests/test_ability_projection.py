"""Synthetic-only tests for streamed supplement parsing and identity-safe joins."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import zstandard

from app.domain.models import EntityRef, NormalizedEvent, SourceRef
from app.ingestion.ability_reader import (
    AbilityReaderDiagnostic,
    AbilitySupplementRecord,
    read_ability_records,
)
from app.reconstruction.ability_builder import project_ability_casts


SERIES_ID = "synthetic-series"
GAME_ID = "synthetic-game"
PLAYER_ID = "synthetic-player"
EVENT_ID = "synthetic-cast-event"
SESSION_ID = "synthetic-session"
TIMESTAMP = "2027-01-01T00:00:00Z"


def _event(
    event_id: str = EVENT_ID,
    *,
    series_id: str = SERIES_ID,
    game_id: str | None = GAME_ID,
    player_id: str | None = PLAYER_ID,
    session_key: str = SESSION_ID,
) -> NormalizedEvent:
    occurred_at = datetime(2027, 1, 1, tzinfo=timezone.utc)
    source = SourceRef(
        event_id=event_id,
        envelope_id="synthetic-envelope",
        series_id=series_id,
        session_key=session_key,
        session_ordinal=1,
        sequence_number=1,
        event_index=0,
        occurred_at=occurred_at,
    )
    return NormalizedEvent(
        event_id=event_id,
        event_type="player-used-ability",
        occurred_at=occurred_at,
        series_id=series_id,
        session_key=session_key,
        session_ordinal=1,
        session_status="confirmed",
        sequence_number=1,
        event_index=0,
        actor=EntityRef(entity_type="player", source_id=player_id),
        game_id=game_id,
        attribution_status="explicit" if game_id else "unassigned",
        source=source,
    )


def _record(**overrides: object) -> AbilitySupplementRecord:
    values: dict[str, object] = {
        "record_id": "synthetic-supplement-row",
        "series_id": SERIES_ID,
        "game_id": GAME_ID,
        "grid_event_id": EVENT_ID,
        "player_id": PLAYER_ID,
        "ability": "synthetic-ability",
        "slot": "synthetic-slot",
        "occurred_at": datetime(2027, 1, 1, tzinfo=timezone.utc),
        "in_grid": True,
        "quality": "ok",
        "position_xyz": None,
        "position_status": "missing",
        "line_number": 1,
        "diagnostics": (),
    }
    values.update(overrides)
    return AbilitySupplementRecord(**values)


def test_ability_reader_streams_records_and_preserves_quality_and_position(tmp_path) -> None:
    rows = [
        {
            "id": "synthetic-row-one",
            "series_id": SERIES_ID,
            "game_id": GAME_ID,
            "grid_event_id": EVENT_ID,
            "player_id": PLAYER_ID,
            "ability": "synthetic-ability",
            "slot": "synthetic-slot",
            "occurred_at": TIMESTAMP,
            "in_grid": True,
            "quality": "ok",
            "interpolated": {"position": {"x": 12.5, "y": 30.0, "z": 4.0}},
        },
        {
            "id": "synthetic-row-two",
            "series_id": SERIES_ID,
            "game_id": GAME_ID,
            "grid_event_id": "synthetic-unjoined-event",
            "player_id": PLAYER_ID,
            "ability": "synthetic-other-ability",
            "occurred_at": TIMESTAMP,
            "in_grid": True,
            "quality": "gap_exceeded",
            "interpolated": {"position": {"x": 100.0, "y": 200.0, "z": 0.0}},
        },
        {"id": "synthetic-row-three", "quality": "missing_both"},
    ]
    payload = "\n".join(json.dumps(row) for row in rows) + "\n"
    path = tmp_path / "synthetic-supplement.jsonl.zst"
    path.write_bytes(zstandard.ZstdCompressor().compress(payload.encode("utf-8")))

    records = read_ability_records(path)
    first = next(records)
    remaining = list(records)

    assert isinstance(first, AbilitySupplementRecord)
    assert first.position_xyz is not None
    assert first.position_xyz.x == 12.5
    assert first.position_status == "usable"
    assert isinstance(remaining[0], AbilitySupplementRecord)
    assert remaining[0].quality == "gap_exceeded"
    assert remaining[0].position_status == "unusable"
    assert isinstance(remaining[1], AbilitySupplementRecord)
    assert remaining[1].occurred_at is None
    assert remaining[1].position_status == "missing"


def test_reader_reports_malformed_lines_without_echoing_payload(tmp_path) -> None:
    path = tmp_path / "synthetic-malformed.jsonl.zst"
    payload = b'{"id":"synthetic-good","quality":"ok"}\n{bad-json}\n'
    path.write_bytes(zstandard.ZstdCompressor().compress(payload))

    output = list(read_ability_records(path))

    assert isinstance(output[0], AbilitySupplementRecord)
    assert isinstance(output[1], AbilityReaderDiagnostic)
    assert output[1].code == "malformed_supplement_json"
    assert "bad-json" not in output[1].message


def test_join_requires_unique_supported_event_and_matching_identities() -> None:
    record = _record()
    candidate = _event()
    joined = project_ability_casts((record,), (candidate,))
    non_grid = project_ability_casts(
        (_record(in_grid=False),),
        (candidate,),
    )
    mismatch = project_ability_casts(
        (_record(game_id="synthetic-other-game"),),
        (candidate,),
    )
    duplicate = project_ability_casts((record,), (candidate, _event()))

    assert joined.casts[0].join_status == "joined"
    assert joined.casts[0].player_ref is not None
    assert PLAYER_ID not in joined.casts[0].player_ref
    assert joined.casts[0].ability == "synthetic-ability"
    assert non_grid.casts[0].join_status == "not_in_grid"
    assert mismatch.casts[0].join_status == "unmatched"
    assert duplicate.casts[0].join_status == "ambiguous"


def test_non_ok_cast_keeps_join_and_metadata_but_marks_position_unusable() -> None:
    point = _record(
        quality="missing_before",
        position_xyz={"x": 1.0, "y": 2.0, "z": 3.0},
        position_status="unusable",
    )

    projection = project_ability_casts((point,), (_event(),))

    cast = projection.casts[0]
    assert cast.join_status == "joined"
    assert cast.quality == "missing_before"
    assert cast.position_status == "unusable"
    assert cast.position_xyz is not None
    assert cast.sources[0].event_id == EVENT_ID


def test_missing_event_id_and_unconfirmed_event_are_not_joined() -> None:
    missing_id = project_ability_casts((_record(grid_event_id=None),), (_event(),))
    unconfirmed = project_ability_casts(
        (_record(),),
        (_event().model_copy(update={"session_status": "ambiguous"}),),
    )

    assert missing_id.casts[0].join_status == "unmatched"
    assert unconfirmed.casts[0].join_status == "ambiguous"
