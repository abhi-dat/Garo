"""Synthetic-only tests for explicit game and round lifecycle projection."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.domain.models import EntityRef, NormalizedEvent, SourceRef
from app.reconstruction.round_builder import build_lifecycle


SERIES_ID = "synthetic-series"
SESSION_ID = "synthetic-session"
GAME_ID = "synthetic-game"
ROUND_ID = "synthetic-round"
TEAM_ID = "synthetic-team"
AT = datetime(2027, 1, 1, tzinfo=timezone.utc)


def _event(
    event_id: str,
    sequence: int,
    event_type: str,
    *,
    game_id: str | None = None,
    round_id: str | None = None,
    actor: EntityRef | None = None,
    session_key: str | None = SESSION_ID,
    session_status: str = "confirmed",
    event_index: int = 0,
) -> NormalizedEvent:
    source = SourceRef(
        event_id=event_id,
        envelope_id=f"envelope-{sequence}",
        series_id=SERIES_ID,
        session_key=session_key,
        session_ordinal=1 if session_key else None,
        sequence_number=sequence,
        event_index=event_index,
        occurred_at=AT + timedelta(seconds=sequence),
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
        event_index=event_index,
        actor=actor,
        game_id=game_id,
        round_id=round_id,
        attribution_status="explicit" if game_id or round_id else "unassigned",
        source=source,
    )


def test_projects_game_round_boundaries_and_winner_from_explicit_evidence() -> None:
    events = (
        _event("game-start", 1, "series-started-game", game_id=GAME_ID),
        _event("round-start", 2, "game-started-round", game_id=GAME_ID, round_id=ROUND_ID),
        _event(
            "round-win",
            3,
            "team-won-round",
            round_id=ROUND_ID,
            actor=EntityRef(entity_type="team", source_id=TEAM_ID),
        ),
        _event("round-end", 4, "game-ended-round", game_id=GAME_ID, round_id=ROUND_ID),
        _event(
            "game-win",
            5,
            "team-won-game",
            game_id=GAME_ID,
            actor=EntityRef(entity_type="team", source_id=TEAM_ID),
        ),
        _event("game-end", 6, "series-ended-game", game_id=GAME_ID),
    )

    projection = build_lifecycle(events)

    assert len(projection.games) == 1
    assert projection.games[0].lifecycle_status == "finished"
    assert projection.games[0].winner_team_id == TEAM_ID
    assert projection.games[0].starts[0].event_id == "game-start"
    assert projection.rounds[0].status == "finished"
    assert projection.rounds[0].winner_team_id == TEAM_ID
    assert projection.rounds[0].winner_events[0].event_id == "round-win"


def test_round_event_uses_only_unique_explicitly_started_game_context() -> None:
    events = (
        _event("game-start", 1, "series-started-game", game_id=GAME_ID),
        _event("round-start", 2, "game-started-round", round_id=ROUND_ID),
    )

    projection = build_lifecycle(events)

    assert len(projection.rounds) == 1
    assert projection.rounds[0].game_id == GAME_ID
    assert projection.rounds[0].round_id == ROUND_ID
    assert projection.rounds[0].status == "started"


def test_missing_round_id_or_ambiguous_game_context_never_creates_round() -> None:
    events = (
        _event("game-start-1", 1, "series-started-game", game_id=GAME_ID),
        _event("game-start-2", 2, "series-started-game", game_id="synthetic-game-2"),
        _event("round-no-id", 3, "game-started-round", game_id=GAME_ID),
        _event("round-no-game", 4, "team-won-round", round_id=ROUND_ID),
    )

    projection = build_lifecycle(events)

    assert projection.rounds == ()
    assert {item.code for item in projection.diagnostics} >= {
        "round_lifecycle_missing_id",
        "round_lifecycle_game_unassigned",
    }


def test_conflicting_winners_and_end_without_start_remain_explicit() -> None:
    events = (
        _event(
            "round-win-a",
            1,
            "team-won-round",
            game_id=GAME_ID,
            round_id=ROUND_ID,
            actor=EntityRef(entity_type="team", source_id="synthetic-team-a"),
        ),
        _event(
            "round-win-b",
            2,
            "team-won-round",
            game_id=GAME_ID,
            round_id=ROUND_ID,
            actor=EntityRef(entity_type="team", source_id="synthetic-team-b"),
        ),
        _event("round-end", 3, "game-ended-round", game_id=GAME_ID, round_id=ROUND_ID),
    )

    projection = build_lifecycle(events)

    round_state = projection.rounds[0]
    assert round_state.status == "contradictory"
    assert round_state.winner_team_id is None
    assert {item.code for item in projection.diagnostics} >= {
        "contradictory_round_lifecycle",
        "round_end_without_start",
    }


def test_session_ambiguity_and_duplicate_game_identity_do_not_merge() -> None:
    events = (
        _event("session-one-start", 1, "series-started-game", game_id=GAME_ID),
        _event(
            "ambiguous-session-end",
            2,
            "series-ended-game",
            game_id=GAME_ID,
            session_key=None,
            session_status="ambiguous",
        ),
        _event(
            "session-two-start",
            1,
            "series-started-game",
            game_id=GAME_ID,
            session_key="synthetic-session-two",
        ),
    )

    projection = build_lifecycle(events)

    assert len(projection.games) == 2
    assert {game.session_key for game in projection.games} == {
        SESSION_ID,
        "synthetic-session-two",
    }
    assert all(game.lifecycle_status == "started" for game in projection.games)
    assert any(item.code == "unconfirmed_lifecycle_session" for item in projection.diagnostics)


def test_confirmed_feed_end_marks_unfinished_lifecycles_incomplete() -> None:
    events = (
        _event("game-start", 1, "series-started-game", game_id=GAME_ID),
        _event("round-start", 2, "game-started-round", game_id=GAME_ID, round_id=ROUND_ID),
        _event("feed-end", 3, "grid-ended-feed"),
    )

    projection = build_lifecycle(events)

    assert projection.games[0].lifecycle_status == "incomplete"
    assert projection.rounds[0].status == "incomplete"


def test_unique_and_ambiguous_reversals_are_not_guessed() -> None:
    unique = build_lifecycle(
        (
            _event("game-start", 1, "series-started-game", game_id=GAME_ID),
            _event("rollback", 2, "series-!started-game", game_id=GAME_ID),
        )
    )
    ambiguous = build_lifecycle(
        (
            _event("game-start-1", 1, "series-started-game", game_id=GAME_ID),
            _event("game-start-2", 2, "series-started-game", game_id=GAME_ID),
            _event("rollback", 3, "series-!started-game", game_id=GAME_ID),
        )
    )

    assert unique.games[0].lifecycle_status == "rolled_back"
    assert ambiguous.games[0].lifecycle_status == "contradictory"
    assert any(item.code == "unresolved_game_reversal" for item in ambiguous.diagnostics)
