"""Synthetic-only tests for session-bound timeline order and pagination."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.domain.models import (
    AbilityCast,
    NormalizedEvent,
    PositionSnapshot,
    SourceRef,
)
from app.reconstruction.timeline_builder import (
    TimelineError,
    build_timeline_page,
)


SERIES_ID = "synthetic-series"
GAME_ID = "synthetic-game"
ROUND_ID = "synthetic-round"
SESSION_A = "synthetic-session-a"
SESSION_B = "synthetic-session-b"
BASE = datetime(2027, 1, 1, tzinfo=timezone.utc)


def _event(
    event_id: str,
    *,
    session: str = SESSION_A,
    second: int = 0,
    sequence: int | None = 1,
    index: int | None = 0,
    event_type: str = "player-damaged-player",
    round_id: str | None = ROUND_ID,
) -> NormalizedEvent:
    occurred_at = BASE + timedelta(seconds=second)
    source = SourceRef(
        event_id=event_id,
        envelope_id=f"envelope-{event_id}",
        series_id=SERIES_ID,
        session_key=session,
        session_ordinal=1,
        sequence_number=sequence,
        event_index=index,
        occurred_at=occurred_at,
    )
    return NormalizedEvent(
        event_id=event_id,
        event_type=event_type,
        occurred_at=occurred_at,
        series_id=SERIES_ID,
        session_key=session,
        session_ordinal=1,
        session_status="confirmed",
        sequence_number=sequence,
        event_index=index,
        game_id=GAME_ID,
        round_id=round_id,
        attribution_status="explicit",
        source=source,
    )


def test_pagination_is_stable_and_has_no_gaps_or_duplicates() -> None:
    events = tuple(_event(f"event-{index}", second=index) for index in range(5))

    first = build_timeline_page(
        events, (), (), game_id=GAME_ID, session_id=SESSION_A, limit=2
    )
    second = build_timeline_page(
        events,
        (),
        (),
        game_id=GAME_ID,
        session_id=SESSION_A,
        limit=2,
        cursor=first.page.next_cursor,
    )
    third = build_timeline_page(
        events,
        (),
        (),
        game_id=GAME_ID,
        session_id=SESSION_A,
        limit=2,
        cursor=second.page.next_cursor,
    )
    repeated = build_timeline_page(
        events, (), (), game_id=GAME_ID, session_id=SESSION_A, limit=2
    )

    pages = (first.page, second.page, third.page)
    returned = [entry.entry_id for page in pages for entry in page.entries]
    assert len(returned) == 5
    assert len(set(returned)) == 5
    assert [entry.entry_id for entry in repeated.page.entries] == [
        entry.entry_id for entry in first.page.entries
    ]
    assert third.page.next_cursor is None


def test_cursor_is_bound_to_session_and_filters() -> None:
    events = tuple(_event(f"event-{index}", second=index) for index in range(3))
    first = build_timeline_page(
        events, (), (), game_id=GAME_ID, session_id=SESSION_A, limit=1
    )

    with pytest.raises(TimelineError, match="session and filter"):
        build_timeline_page(
            events,
            (),
            (),
            game_id=GAME_ID,
            session_id=SESSION_A,
            kind="kill",
            cursor=first.page.next_cursor,
        )
    with pytest.raises(TimelineError, match="session"):
        build_timeline_page(
            events,
            (),
            (),
            game_id=GAME_ID,
            session_id=SESSION_B,
            cursor=first.page.next_cursor,
        )


def test_multiple_sessions_never_share_one_page_and_order_status_is_evidence_based() -> None:
    disjoint = (
        _event("early", session=SESSION_A, second=0),
        _event("late", session=SESSION_B, second=10),
    )
    overlapping = (
        _event("overlap-a", session=SESSION_A, second=0),
        _event("overlap-b", session=SESSION_B, second=0),
    )

    with pytest.raises(TimelineError, match="session_id is required"):
        build_timeline_page(disjoint, (), (), game_id=GAME_ID)
    ordered = build_timeline_page(
        disjoint, (), (), game_id=GAME_ID, session_id=SESSION_A
    )
    ambiguous = build_timeline_page(
        overlapping, (), (), game_id=GAME_ID, session_id=SESSION_A
    )

    assert ordered.page.global_order_status == "established"
    assert ordered.page.session_keys == (SESSION_A,)
    assert ambiguous.page.global_order_status == "ambiguous"
    assert ambiguous.page.session_keys == (SESSION_A,)


def test_timeline_orders_by_time_then_sequence_then_event_index_and_reports_inversion() -> None:
    events = (
        _event("seq-two", second=2, sequence=2, index=0),
        _event("seq-three", second=1, sequence=3, index=0),
        _event("tie-later-index", second=3, sequence=4, index=1),
        _event("tie-earlier-index", second=3, sequence=4, index=0),
    )

    projection = build_timeline_page(
        events, (), (), game_id=GAME_ID, session_id=SESSION_A
    )

    assert [entry.source_event_id for entry in projection.page.entries] == [
        "seq-three",
        "seq-two",
        "tie-earlier-index",
        "tie-later-index",
    ]
    assert any(
        diagnostic.code == "timeline_timestamp_sequence_inversion"
        for diagnostic in projection.diagnostics
    )


def test_round_kind_positions_and_casts_are_referenced_not_embedded() -> None:
    event = _event("kill-event", event_type="player-killed-player")
    position = PositionSnapshot(
        player_ref="opaque-player-ref",
        game_id=GAME_ID,
        round_id=ROUND_ID,
        session_key=SESSION_A,
        occurred_at=event.occurred_at,
        raw_cm={"x": 1.0, "y": 2.0},
        sources=(event.source,),
    )
    cast = AbilityCast(
        cast_event_id=event.event_id,
        supplement_source_id="synthetic-cast-row",
        series_id=SERIES_ID,
        player_ref="opaque-player-ref",
        game_id=GAME_ID,
        round_id=ROUND_ID,
        session_key=SESSION_A,
        occurred_at=event.occurred_at,
        ability="synthetic-ability",
        quality="ok",
        position_status="missing",
        in_grid=True,
        join_status="joined",
        sources=(event.source,),
    )

    projection = build_timeline_page(
        (event,),
        (position,),
        (cast,),
        game_id=GAME_ID,
        session_id=SESSION_A,
        round_id=ROUND_ID,
        kind="kill",
    )

    assert len(projection.page.entries) == 1
    assert projection.page.entries[0].entry_type == "event"
    assert projection.page.entries[0].canonical_ref == "event:kill-event"

    all_kinds = build_timeline_page(
        (event,), (position,), (cast,), game_id=GAME_ID, session_id=SESSION_A
    )
    assert {entry.entry_type for entry in all_kinds.page.entries} == {
        "event",
        "position",
        "ability_cast",
    }
