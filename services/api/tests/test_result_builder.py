"""Synthetic-only tests for game-scoped reconstruction composition."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.domain.models import (
    EntityRef,
    FeedSession,
    GameStatePatch,
    NormalizedEvent,
    PlayerStatePatch,
    ReconstructionDiagnostic,
    SeriesStatePatch,
    SourceRef,
    TeamStatePatch,
)
from app.ingestion.ability_reader import AbilitySupplementRecord
from app.reconstruction.result_builder import (
    build_reconstruction_result,
    game_detail,
)


SERIES_ID = "synthetic-series"
GAME_ID = "synthetic-game"
ROUND_ID = "synthetic-round"
SESSION_ID = "synthetic-series:session:1"
PLAYER_ID = "fictional-player-17"
TEAM_ID = "fictional-team-blue"
BASE = datetime(2027, 1, 1, tzinfo=timezone.utc)


def _event(
    event_id: str,
    event_type: str,
    sequence: int,
    *,
    game_id: str | None = GAME_ID,
    round_id: str | None = None,
    actor: EntityRef | None = None,
    patch: SeriesStatePatch | None = None,
) -> NormalizedEvent:
    occurred_at = BASE + timedelta(seconds=sequence)
    source = SourceRef(
        event_id=event_id,
        envelope_id=f"envelope-{sequence}",
        series_id=SERIES_ID,
        session_key=SESSION_ID,
        session_ordinal=1,
        sequence_number=sequence,
        event_index=0,
        occurred_at=occurred_at,
    )
    return NormalizedEvent(
        event_id=event_id,
        event_type=event_type,
        occurred_at=occurred_at,
        series_id=SERIES_ID,
        session_key=SESSION_ID,
        session_ordinal=1,
        session_status="confirmed",
        sequence_number=sequence,
        event_index=0,
        actor=actor,
        game_id=game_id,
        round_id=round_id,
        attribution_status="explicit" if game_id or round_id else "unassigned",
        source=source,
        state_patch=patch,
        state_patch_source="series_state" if patch else None,
    )


def _fixture() -> tuple[NormalizedEvent, ...]:
    state = SeriesStatePatch(
        games=[
            GameStatePatch(
                game_id=GAME_ID,
                map_name="Synthetic Arena",
                map_bounds={
                    "min_x": 0.0,
                    "max_x": 100.0,
                    "min_y": 0.0,
                    "max_y": 200.0,
                },
                teams=[
                    TeamStatePatch(
                        team_id=TEAM_ID,
                        players=[
                            PlayerStatePatch(
                                player_id=PLAYER_ID,
                                name="Fictional Alias",
                                position={"x": 25.0, "y": 100.0},
                            )
                        ],
                    )
                ],
            )
        ],
        full_snapshot=True,
    )
    return (
        _event("game-start", "series-started-game", 1),
        _event(
            "round-start",
            "game-started-round",
            2,
            round_id=ROUND_ID,
        ),
        _event(
            "state-snapshot",
            "series-updated-game",
            3,
            patch=state,
        ),
        _event(
            "cast-event",
            "player-used-ability",
            4,
            actor=EntityRef(entity_type="player", source_id=PLAYER_ID),
        ),
        _event("round-end", "game-ended-round", 5, round_id=ROUND_ID),
        _event("game-end", "series-ended-game", 6),
    )


def test_composer_reduces_series_context_then_projects_selected_game() -> None:
    record = AbilitySupplementRecord(
        record_id="synthetic-cast-row",
        series_id=SERIES_ID,
        game_id=GAME_ID,
        grid_event_id="cast-event",
        player_id=PLAYER_ID,
        ability="fictional-ability",
        slot="fictional-slot",
        occurred_at=BASE + timedelta(seconds=4),
        in_grid=True,
        quality="ok",
        position_xyz=None,
        position_status="missing",
        line_number=1,
    )

    result = build_reconstruction_result(
        SERIES_ID,
        GAME_ID,
        _fixture(),
        map_name="Synthetic Arena",
        sessions=(
            FeedSession(
                series_id=SERIES_ID,
                session_key=SESSION_ID,
                ordinal=1,
                status="confirmed",
                started=True,
                ended=True,
            ),
        ),
        ability_records=(record,),
    )

    assert result.game.lifecycle_status == "finished"
    assert result.game.round_ids == (ROUND_ID,)
    assert result.rounds[0].status == "finished"
    assert result.trusted
    assert result.positions[0].raw_cm.x == 25.0
    assert result.positions[0].bounds_normalized.x == 0.25
    assert result.positions[0].round_id == ROUND_ID
    assert result.ability_casts[0].join_status == "joined"
    assert result.timeline.session_keys == (SESSION_ID,)
    assert result.completeness == "complete"

    safe_detail = game_detail(result)
    rendered = safe_detail.model_dump_json()
    assert PLAYER_ID not in rendered
    assert "Fictional Alias" not in rendered
    assert safe_detail.players[0].startswith("player_")
    assert not hasattr(safe_detail, "state")
    assert not hasattr(safe_detail, "events")

    private_diagnostic = ReconstructionDiagnostic(
        code="synthetic-player-scope",
        scope="player",
        scope_id=f"games/{GAME_ID}/teams/{TEAM_ID}/players/{PLAYER_ID}/position",
        message="Synthetic diagnostic.",
    )
    sanitized = game_detail(
        result.model_copy(update={"diagnostics": (private_diagnostic,)})
    )
    assert PLAYER_ID not in sanitized.model_dump_json()
    assert sanitized.diagnostics[0].scope_id == safe_detail.players[0]
