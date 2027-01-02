"""Synthetic-only tests for point-in-time player position projection."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.domain.models import (
    Game,
    GameStatePatch,
    NormalizedEvent,
    PlayerStatePatch,
    SeriesStatePatch,
    SourceRef,
    TeamStatePatch,
)
from app.reconstruction.position_builder import project_positions


SERIES_ID = "synthetic-series"
SESSION_ID = "synthetic-session"
GAME_ID = "synthetic-game"
ROUND_ID = "synthetic-round"
TEAM_ID = "synthetic-team"
PLAYER_ID = "synthetic-player"
AT = datetime(2027, 1, 1, tzinfo=timezone.utc)


def _event(
    event_id: str,
    sequence: int,
    *,
    event_type: str = "series-updated-game",
    game_id: str | None = GAME_ID,
    round_id: str | None = None,
    player: PlayerStatePatch | None = None,
    full: bool = False,
    session_key: str | None = SESSION_ID,
    session_status: str = "confirmed",
    incomplete_scopes: tuple[str, ...] = (),
) -> NormalizedEvent:
    source = SourceRef(
        event_id=event_id,
        envelope_id=f"envelope-{sequence}",
        series_id=SERIES_ID,
        session_key=session_key,
        session_ordinal=1 if session_key else None,
        sequence_number=sequence,
        event_index=0,
        occurred_at=AT + timedelta(seconds=sequence),
    )
    games = []
    if game_id is not None:
        players = [player] if player is not None else []
        games = [
            GameStatePatch(
                game_id=game_id,
                teams=[
                    TeamStatePatch(
                        team_id=TEAM_ID,
                        players=players,
                    )
                ],
            )
        ]
    patch = SeriesStatePatch(
        games=games,
        full_snapshot=full,
        incomplete_scopes=incomplete_scopes,
    )
    return NormalizedEvent(
        event_id=event_id,
        event_type=event_type,
        occurred_at=source.occurred_at,
        series_id=SERIES_ID,
        session_key=session_key,
        session_ordinal=1 if session_key else None,
        session_status=session_status,
        sequence_number=sequence,
        event_index=0,
        game_id=game_id,
        round_id=round_id,
        attribution_status="explicit" if game_id or round_id else "unassigned",
        source=source,
        state_patch=patch,
        state_patch_source="series_state",
    )


def test_projects_raw_point_in_time_position_with_opaque_player_ref() -> None:
    event = _event(
        "snapshot",
        1,
        player=PlayerStatePatch(
            player_id=PLAYER_ID,
            name="Synthetic Alias",
            position={"x": 123.5, "y": -42.0},
        ),
        full=True,
    )

    projection = project_positions((event,))

    assert len(projection.positions) == 1
    snapshot = projection.positions[0]
    assert snapshot.raw_cm is not None
    assert (snapshot.raw_cm.x, snapshot.raw_cm.y) == (123.5, -42.0)
    assert snapshot.observation_status == "observed"
    assert snapshot.round_id is None
    assert snapshot.sources[0].event_id == "snapshot"
    assert projection.players[0].source_player_id == PLAYER_ID
    assert PLAYER_ID not in projection.players[0].player_ref


def test_partial_omission_is_not_a_new_sample_and_full_omission_is_unknown() -> None:
    first = _event(
        "position-present",
        1,
        player=PlayerStatePatch(
            player_id=PLAYER_ID,
            position={"x": 10, "y": 20},
        ),
    )
    partial_omission = _event(
        "position-omitted-partial",
        2,
        player=PlayerStatePatch(player_id=PLAYER_ID),
    )
    full_omission = _event(
        "position-omitted-full",
        3,
        player=PlayerStatePatch(player_id=PLAYER_ID),
        full=True,
    )

    projection = project_positions((first, partial_omission, full_omission))

    assert [item.observation_status for item in projection.positions] == [
        "observed",
        "unknown",
    ]
    assert projection.positions[0].raw_cm is not None
    assert projection.positions[1].raw_cm is None


def test_missing_invalid_and_non_finite_positions_are_explicit() -> None:
    events = (
        _event(
            "position-null",
            1,
            player=PlayerStatePatch(player_id=PLAYER_ID, position=None),
        ),
        _event(
            "position-invalid",
            2,
            player=PlayerStatePatch(
                player_id=PLAYER_ID,
                position={"x": float("inf"), "y": 1.0},
            ),
        ),
        _event(
            "position-malformed-scalar",
            3,
            player=PlayerStatePatch(player_id=PLAYER_ID),
            incomplete_scopes=(
                f"games/{GAME_ID}/teams/{TEAM_ID}/players/{PLAYER_ID}/position",
            ),
        ),
    )

    projection = project_positions(events)

    assert [item.observation_status for item in projection.positions] == [
        "missing",
        "invalid",
        "invalid",
    ]
    assert all(item.raw_cm is None for item in projection.positions)
    assert all(item.raw_cm is None or (item.raw_cm.x, item.raw_cm.y) != (0, 0) for item in projection.positions)


def test_explicit_round_context_and_rolled_back_games_are_respected() -> None:
    game_start = _event("game-start", 1, event_type="series-started-game")
    round_start = _event(
        "round-start",
        2,
        event_type="game-started-round",
        round_id=ROUND_ID,
    )
    state = _event(
        "position",
        3,
        player=PlayerStatePatch(player_id=PLAYER_ID, position={"x": 2, "y": 3}),
    )
    rolled_back = Game(
        game_id=GAME_ID,
        series_id=SERIES_ID,
        session_key=SESSION_ID,
        lifecycle_status="rolled_back",
    )

    projection = project_positions((game_start, round_start, state), games=(rolled_back,))

    assert projection.positions == ()

    valid_projection = project_positions((game_start, round_start, state))
    assert valid_projection.positions[0].round_id == ROUND_ID


def test_ambiguous_session_positions_are_not_projected() -> None:
    event = _event(
        "ambiguous-position",
        1,
        player=PlayerStatePatch(
            player_id=PLAYER_ID,
            position={"x": 1, "y": 2},
        ),
        session_key=None,
        session_status="ambiguous",
    )

    projection = project_positions((event,))

    assert projection.positions == ()
    assert projection.diagnostics[0].code == "unconfirmed_position_session"
