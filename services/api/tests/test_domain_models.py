"""Synthetic-only tests for canonical Phase 2 domain contracts."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from app.domain.models import (
    AbilityCast,
    CoordinateResult,
    FeedSession,
    Game,
    MapBounds,
    Match,
    NormalizedEvent,
    Player,
    Point2,
    Point3,
    PositionSnapshot,
    Provenance,
    ProvenancedValue,
    ReconstructionDiagnostic,
    ReconstructionResult,
    Round,
    SeriesStatePatch,
    SourceRef,
    TimelineEntry,
    TimelinePage,
)


SERIES_ID = "synthetic-series"
GAME_ID = "synthetic-game"
SESSION_ID = "synthetic-series-session-1"
PLAYER_REF = "player-ref-1"
SOURCE_PLAYER_ID = "synthetic-grid-player-1"
ROUND_ID = "synthetic-round"


def _source(event_id: str = "synthetic-event") -> SourceRef:
    return SourceRef(
        event_id=event_id,
        envelope_id="synthetic-envelope",
        series_id=SERIES_ID,
        session_key=SESSION_ID,
        session_ordinal=1,
        sequence_number=7,
        event_index=2,
        occurred_at=datetime(2027, 1, 1, 12, 0, tzinfo=timezone(timedelta(hours=5))),
    )


def test_source_ref_requires_timezone_and_serializes_utc() -> None:
    source = _source()

    assert source.occurred_at.tzinfo is not None
    assert source.occurred_at.utcoffset() == timedelta(0)
    assert "2027-01-01T07:00:00Z" in source.model_dump_json()

    with pytest.raises(ValidationError):
        _source().__class__(
            event_id="no-zone",
            series_id=SERIES_ID,
            sequence_number=1,
            event_index=0,
            occurred_at=datetime(2027, 1, 1, 12, 0),
        )


def test_required_identity_fields_are_enforced() -> None:
    with pytest.raises(ValidationError):
        Match(series_id="")
    with pytest.raises(ValidationError):
        Player(source_player_id="", player_ref=PLAYER_REF)
    with pytest.raises(ValidationError):
        Round(round_id="", game_id=GAME_ID)
    with pytest.raises(ValidationError):
        SourceRef(
            event_id="",
            series_id=SERIES_ID,
            occurred_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
        )


@pytest.mark.parametrize("sequence,event_index", [(-1, 0), (0, -1)])
def test_source_ordering_cannot_be_negative(sequence: int, event_index: int) -> None:
    with pytest.raises(ValidationError):
        SourceRef(
            event_id="synthetic-event",
            series_id=SERIES_ID,
            sequence_number=sequence,
            event_index=event_index,
            occurred_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
        )


def test_normalized_event_preserves_source_and_reversal_relationship() -> None:
    source = _source("synthetic-reversal")
    event = NormalizedEvent(
        event_id=source.event_id,
        event_type="synthetic-!started-game",
        occurred_at=source.occurred_at,
        series_id=SERIES_ID,
        session_key=SESSION_ID,
        session_ordinal=1,
        session_status="confirmed",
        sequence_number=7,
        event_index=2,
        action="!started",
        game_id=GAME_ID,
        attribution_status="explicit",
        source=source,
        reversal_of_event_id="synthetic-original-start",
        reversal_status="ambiguous",
    )

    assert event.reversal_of_event_id == "synthetic-original-start"
    assert event.reversal_status == "ambiguous"
    assert event.source.event_id == "synthetic-reversal"
    assert event.state_patch is None


def test_full_and_partial_series_state_presence_is_distinguishable() -> None:
    partial = SeriesStatePatch(games=[{"game_id": GAME_ID, "teams": None}])
    assert partial.full_snapshot is False
    assert "games" in partial.model_fields_set
    assert "format" not in partial.model_fields_set
    assert "games" in partial.model_fields_set
    assert partial.games is not None
    assert partial.games[0].teams is None

    full = SeriesStatePatch(
        series_id=SERIES_ID,
        games=[{"game_id": GAME_ID, "teams": []}],
        full_snapshot=True,
    )
    assert full.full_snapshot is True
    assert full.games is not None
    assert full.games[0].teams == []


def test_provenance_distinguishes_unknown_null_and_conflict() -> None:
    source = _source("synthetic-state-source")
    provenance = Provenance(
        field_path="game.team.score",
        scope="game",
        source=source,
        status="known",
    )

    known = ProvenancedValue(status="known", value=3, provenance=(provenance,))
    explicit_null = ProvenancedValue(status="known", value=None, provenance=(provenance,))
    unknown = ProvenancedValue(status="unknown")
    conflicted = ProvenancedValue(status="conflicted", provenance=(provenance,))

    assert known.value == 3
    assert explicit_null.is_explicit_null()
    assert unknown.value is None
    assert conflicted.status == "conflicted"


def test_match_session_game_player_and_round_contracts() -> None:
    session = FeedSession(
        session_key=SESSION_ID,
        series_id=SERIES_ID,
        ordinal=1,
        metadata_session="1",
        status="confirmed",
        started=True,
        ended=True,
    )
    player = Player(
        source_player_id=SOURCE_PLAYER_ID,
        player_ref=PLAYER_REF,
        team_id="synthetic-team",
    )
    game = Game(
        game_id=GAME_ID,
        series_id=SERIES_ID,
        session_key=SESSION_ID,
        map_name="Synthetic Map",
        lifecycle_status="finished",
        round_ids=(ROUND_ID,),
        player_refs=(PLAYER_REF,),
    )
    match = Match(
        series_id=SERIES_ID,
        game_ids=(GAME_ID,),
        sessions=(session,),
        completeness="partial",
    )
    round_model = Round(
        round_id=ROUND_ID,
        game_id=GAME_ID,
        session_key=SESSION_ID,
        status="finished",
        starts=(_source("synthetic-round-start"),),
        ends=(_source("synthetic-round-end"),),
    )

    assert match.sessions[0].metadata_session == "1"
    assert player.source_player_id != player.player_ref
    assert game.lifecycle_status == "finished"
    assert round_model.round_id == ROUND_ID
    assert round_model.ordinal is None


def test_lifecycle_status_rejects_unrecognized_value() -> None:
    with pytest.raises(ValidationError):
        Game(
            game_id=GAME_ID,
            series_id=SERIES_ID,
            lifecycle_status="invented",
        )


def test_state_patch_records_origin_and_incomplete_collection_scope() -> None:
    patch = SeriesStatePatch(
        games=[{"game_id": GAME_ID}],
        patch_source="series_state_delta",
        incomplete_scopes=(f"games/{GAME_ID}/teams",),
    )

    assert patch.patch_source == "series_state_delta"
    assert patch.incomplete_scopes == (f"games/{GAME_ID}/teams",)


def test_valid_and_invalid_position_coordinates() -> None:
    point = Point2(x=10.5, y=-2.0)
    observed = PositionSnapshot(
        player_ref=PLAYER_REF,
        game_id=GAME_ID,
        round_id=ROUND_ID,
        session_key=SESSION_ID,
        occurred_at=datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc),
        raw_cm=point,
        observation_status="observed",
        sources=(_source(),),
    )

    assert observed.raw_cm == point
    assert observed.occurred_at == datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)

    with pytest.raises(ValidationError):
        Point2(x=float("nan"), y=1.0)
    with pytest.raises(ValidationError):
        Point3(x=1.0, y=float("inf"), z=3.0)
    with pytest.raises(ValidationError):
        PositionSnapshot(
            player_ref=PLAYER_REF,
            occurred_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
            observation_status="observed",
            raw_cm=None,
        )
    with pytest.raises(ValidationError):
        PositionSnapshot(
            player_ref=PLAYER_REF,
            occurred_at=datetime(2027, 1, 1),
            raw_cm=Point2(x=1.0, y=1.0),
        )


def test_missing_and_out_of_bounds_positions_remain_explicit() -> None:
    missing = PositionSnapshot(
        player_ref=PLAYER_REF,
        game_id=GAME_ID,
        occurred_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
        observation_status="missing",
        bounds_status="unknown",
    )
    outside = CoordinateResult(
        raw_cm=Point2(x=-5.0, y=20.0),
        bounds_normalized=Point2(x=-0.05, y=1.2),
        bounds_status="outside",
        warnings=("outside-included-bounds",),
    )

    assert missing.raw_cm is None
    assert missing.observation_status == "missing"
    assert outside.raw_cm == Point2(x=-5.0, y=20.0)
    assert outside.bounds_normalized == Point2(x=-0.05, y=1.2)
    assert outside.bounds_status == "outside"


def test_map_bounds_require_positive_spans() -> None:
    bounds = MapBounds(min_x=0, max_x=100, min_y=-50, max_y=50)
    assert bounds.max_x == 100

    with pytest.raises(ValidationError):
        MapBounds(min_x=10, max_x=10, min_y=0, max_y=100)


def test_raw_normalized_and_visual_coordinates_are_separate() -> None:
    raw = Point2(x=25.0, y=25.0)
    normalized = Point2(x=0.25, y=0.75)
    visual = Point2(x=75.0, y=25.0)

    snapshot = PositionSnapshot(
        player_ref=PLAYER_REF,
        occurred_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
        raw_cm=raw,
        bounds_normalized=normalized,
        visual_coordinate=visual,
        calibration_version="synthetic-map-v1",
        bounds_status="inside",
        observation_status="observed",
    )

    assert snapshot.raw_cm == raw
    assert snapshot.bounds_normalized == normalized
    assert snapshot.visual_coordinate == visual
    assert snapshot.calibration_version == "synthetic-map-v1"


def test_optional_game_and_round_attribution() -> None:
    snapshot = PositionSnapshot(
        player_ref=PLAYER_REF,
        occurred_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
        raw_cm=Point2(x=1.0, y=2.0),
        game_id=None,
        round_id=None,
        observation_status="unattributed",
    )

    assert snapshot.game_id is None
    assert snapshot.round_id is None
    assert snapshot.observation_status == "unattributed"


def test_ability_cast_requires_source_event_when_joined() -> None:
    timestamp = datetime(2027, 1, 1, tzinfo=timezone.utc)
    cast = AbilityCast(
        cast_event_id="synthetic-grid-ability-event",
        player_ref=PLAYER_REF,
        game_id=GAME_ID,
        round_id=ROUND_ID,
        occurred_at=timestamp,
        position_xyz=Point3(x=10.0, y=20.0, z=30.0),
        quality="ok",
        in_grid=True,
        join_status="joined",
    )

    assert cast.position_xyz.z == 30.0
    assert cast.join_status == "joined"

    with pytest.raises(ValidationError):
        AbilityCast(
            cast_event_id=None,
            occurred_at=timestamp,
            in_grid=True,
            join_status="joined",
        )


def test_timeline_entries_use_utc_and_explicit_uncertain_order() -> None:
    entry = TimelineEntry(
        entry_id="synthetic-timeline-entry",
        entry_type="event",
        occurred_at=datetime(2027, 1, 1, 12, 0, tzinfo=timezone(timedelta(hours=2))),
        session_key=SESSION_ID,
        session_sequence=4,
        event_index=1,
        canonical_ref="normalized-event:synthetic-event",
        source_event_id="synthetic-event",
        uncertain_order=False,
    )
    page = TimelinePage(
        entries=(entry,),
        next_cursor=None,
        session_keys=(SESSION_ID,),
        global_order_status="established",
    )

    assert entry.occurred_at.utcoffset() == timedelta(0)
    assert page.global_order_status == "established"

    with pytest.raises(ValidationError):
        TimelineEntry(
            entry_id="invalid-order",
            entry_type="event",
            occurred_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
            session_key=SESSION_ID,
            session_sequence=-1,
            canonical_ref="normalized-event:invalid",
        )


def test_reconstruction_result_completion_diagnostics_and_serialization() -> None:
    game = Game(
        game_id=GAME_ID,
        series_id=SERIES_ID,
        session_key=SESSION_ID,
        lifecycle_status="started",
    )
    diagnostic = ReconstructionDiagnostic(
        code="synthetic_partial_round",
        severity="warning",
        scope="round",
        scope_id=ROUND_ID,
        source_event_ids=("synthetic-round-start",),
        message="Synthetic round has no end evidence.",
    )
    result = ReconstructionResult(
        series_id=SERIES_ID,
        game_id=GAME_ID,
        session_keys=(SESSION_ID,),
        game=game,
        completeness="partial",
        trusted=False,
        diagnostics=(diagnostic,),
    )

    payload = result.model_dump(mode="json")
    restored = ReconstructionResult.model_validate(payload)

    assert restored.game.game_id == GAME_ID
    assert restored.completeness == "partial"
    assert restored.trusted is False
    assert restored.diagnostics[0].source_event_ids == ("synthetic-round-start",)
