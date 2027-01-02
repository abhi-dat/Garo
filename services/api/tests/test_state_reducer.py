"""Synthetic-only tests for session-scoped state reduction."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.domain.models import (
    GameStatePatch,
    NormalizedEvent,
    SeriesStatePatch,
    SourceRef,
)
from app.reconstruction.state_reducer import reduce_state


SERIES_ID = "synthetic-series"
SESSION_ID = "synthetic-session"
GAME_ID = "synthetic-game"
OTHER_GAME_ID = "synthetic-other-game"
TEAM_ID = "synthetic-team"
PLAYER_ID = "synthetic-player"
AT = datetime(2027, 1, 1, tzinfo=timezone.utc)


def _event(
    event_id: str,
    sequence: int,
    *,
    event_type: str = "series-updated-game",
    game_id: str | None = None,
    patch: SeriesStatePatch | None = None,
    session_key: str | None = SESSION_ID,
    session_status: str = "confirmed",
    event_index: int = 0,
    occurred_at: datetime | None = None,
    reversal_of_event_id: str | None = None,
) -> NormalizedEvent:
    source = SourceRef(
        event_id=event_id,
        envelope_id=f"envelope-{sequence}",
        series_id=SERIES_ID,
        session_key=session_key,
        session_ordinal=1 if session_key else None,
        sequence_number=sequence,
        event_index=event_index,
        occurred_at=occurred_at or AT + timedelta(seconds=sequence),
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
        game_id=game_id,
        attribution_status="explicit" if game_id else "unassigned",
        source=source,
        state_patch=patch,
        state_patch_source=patch.patch_source if patch else None,
        reversal_of_event_id=reversal_of_event_id,
    )


def _full_patch(*games: GameStatePatch) -> SeriesStatePatch:
    return SeriesStatePatch(
        games=list(games),
        full_snapshot=True,
        patch_source="series_state",
    )


def _game(
    game_id: str,
    *,
    map_name: str | None = None,
    map_name_set: bool = True,
    teams: list[dict[str, object]] | None = None,
) -> GameStatePatch:
    values: dict[str, object] = {"game_id": game_id}
    if map_name_set:
        values["map_name"] = map_name
    if teams is not None:
        values["teams"] = teams
    return GameStatePatch.model_validate(values)


def test_full_snapshot_replaces_valid_membership_but_retains_history() -> None:
    first = _event(
        "snapshot-one",
        1,
        patch=_full_patch(
            _game(
                GAME_ID,
                map_name="Synthetic A",
                teams=[
                    {
                        "team_id": TEAM_ID,
                        "players": [{"player_id": PLAYER_ID, "name": "Invented"}],
                    }
                ],
            ),
            _game(OTHER_GAME_ID, map_name="Synthetic B", teams=[]),
        ),
    )
    second = _event(
        "snapshot-two",
        2,
        patch=_full_patch(_game(OTHER_GAME_ID, teams=[], map_name_set=False)),
    )

    projection = reduce_state((first, second)).sessions[0]

    assert projection.memberships["games"] == (OTHER_GAME_ID,)
    assert projection.memberships[f"games/{OTHER_GAME_ID}/teams"] == ()
    assert f"games/{GAME_ID}/map_name" in projection.values
    assert projection.values[f"games/{OTHER_GAME_ID}/map_name"].status == "unknown"
    assert projection.value_history[f"games/{OTHER_GAME_ID}/map_name"][0].value == "Synthetic B"
    assert projection.historical_memberships["games"] == (GAME_ID, OTHER_GAME_ID)
    assert projection.membership_sources["games"][-1].event_id == "snapshot-two"


def test_partial_patch_preserves_omissions_and_tracks_explicit_null_provenance() -> None:
    initial = _event(
        "snapshot",
        1,
        patch=_full_patch(_game(GAME_ID, map_name="Synthetic Map", teams=[])),
    )
    changed = _event(
        "partial",
        2,
        patch=SeriesStatePatch(
            games=[_game(GAME_ID, map_name="Updated Map", map_name_set=True)]
        ),
    )
    explicit_null = _event(
        "explicit-null",
        3,
        patch=SeriesStatePatch(games=[_game(GAME_ID, map_name=None)]),
    )

    projection = reduce_state((initial, changed, explicit_null)).sessions[0]
    value = projection.values[f"games/{GAME_ID}/map_name"]

    assert value.is_explicit_null()
    assert value.provenance[-1].source.event_id == "explicit-null"
    assert projection.memberships["games"] == (GAME_ID,)
    assert projection.collection_status["games"] == "partial"


def test_malformed_full_collection_does_not_clear_prior_membership() -> None:
    initial = _event(
        "snapshot",
        1,
        patch=_full_patch(_game(GAME_ID, teams=[])),
    )
    malformed = _event(
        "malformed-snapshot",
        2,
        patch=SeriesStatePatch(
            games=[_game(OTHER_GAME_ID, teams=[])],
            full_snapshot=True,
            incomplete_scopes=("games",),
        ),
    )

    projection = reduce_state((initial, malformed)).sessions[0]

    assert projection.memberships["games"] == (GAME_ID, OTHER_GAME_ID)
    assert projection.collection_status["games"] == "stale"
    assert projection.trusted is False
    assert any(item.code == "incomplete_state_collection" for item in projection.diagnostics)


def test_supported_delta_merges_by_id_without_replacing_collection() -> None:
    initial = _event(
        "snapshot",
        1,
        patch=_full_patch(_game(GAME_ID, map_name="Original", teams=[])),
    )
    delta = _event(
        "delta",
        2,
        patch=SeriesStatePatch(
            games=[_game(GAME_ID, map_name="Delta", map_name_set=True)],
            patch_source="series_state_delta",
        ),
    )

    projection = reduce_state((initial, delta)).sessions[0]

    assert projection.memberships["games"] == (GAME_ID,)
    assert projection.values[f"games/{GAME_ID}/map_name"].value == "Delta"
    assert projection.values[f"games/{GAME_ID}/map_name"].provenance[-1].source.event_id == "delta"


def test_unsupported_delta_scope_is_not_applied_and_marks_uncertainty() -> None:
    initial = _event(
        "snapshot",
        1,
        patch=_full_patch(_game(GAME_ID, map_name="Original", teams=[])),
    )
    unsupported = _event(
        "unsupported-delta",
        2,
        patch=SeriesStatePatch(
            games=[_game(GAME_ID, map_name="Untrusted", map_name_set=True)],
            patch_source="series_state_delta",
            incomplete_scopes=(f"games/{GAME_ID}",),
        ),
    )

    projection = reduce_state((initial, unsupported)).sessions[0]

    assert projection.values[f"games/{GAME_ID}/map_name"].value == "Original"
    assert projection.values[f"games/{GAME_ID}/map_name"].status == "stale"
    assert projection.trusted is False


def test_unique_game_start_reversal_removes_current_membership_and_keeps_history() -> None:
    snapshot = _event(
        "snapshot",
        1,
        patch=_full_patch(_game(GAME_ID, map_name="Abandoned", teams=[])),
    )
    start = _event("start", 2, event_type="series-started-game", game_id=GAME_ID)
    reversal = _event("reversal", 3, event_type="series-!started-game", game_id=GAME_ID)

    projection = reduce_state((snapshot, start, reversal)).sessions[0]

    assert GAME_ID not in projection.memberships["games"]
    assert projection.values[f"games/{GAME_ID}/map_name"].value == "Abandoned"
    assert any(item.code == "game_start_rolled_back" for item in projection.diagnostics)


def test_ambiguous_reversal_marks_game_uncertain_without_mutating_identity() -> None:
    snapshot = _event(
        "snapshot",
        1,
        patch=_full_patch(_game(GAME_ID, map_name="Synthetic", teams=[])),
    )
    start_one = _event("start-one", 2, event_type="series-started-game", game_id=GAME_ID)
    start_two = _event("start-two", 3, event_type="series-started-game", game_id=GAME_ID)
    reversal = _event("reversal", 4, event_type="series-!started-game", game_id=GAME_ID)

    projection = reduce_state((snapshot, start_one, start_two, reversal)).sessions[0]

    assert GAME_ID in projection.memberships["games"]
    assert projection.values[f"games/{GAME_ID}/map_name"].status == "stale"
    assert any(item.code == "unresolved_game_start_reversal" for item in projection.diagnostics)


def test_later_complete_full_snapshot_recovers_only_represented_scope() -> None:
    initial = _event(
        "snapshot",
        1,
        patch=_full_patch(_game(GAME_ID, map_name="Before", teams=[])),
    )
    unresolved = _event(
        "unresolved-reversal",
        2,
        event_type="series-!started-game",
        game_id=GAME_ID,
    )
    recovery = _event(
        "recovery",
        3,
        patch=_full_patch(_game(GAME_ID, map_name="After", teams=[])),
    )

    projection = reduce_state((initial, unresolved, recovery)).sessions[0]

    assert projection.trusted is True
    assert projection.values[f"games/{GAME_ID}/map_name"].value == "After"
    assert projection.values[f"games/{GAME_ID}/map_name"].status == "known"
    assert any(item.source_event_ids == ("unresolved-reversal",) for item in projection.diagnostics)


def test_conflicted_attribution_does_not_apply_patch() -> None:
    initial = _event(
        "snapshot",
        1,
        patch=_full_patch(_game(GAME_ID, map_name="Before", teams=[])),
    )
    conflicted = _event(
        "conflicted-update",
        2,
        game_id=GAME_ID,
        patch=SeriesStatePatch(
            games=[_game(GAME_ID, map_name="After", map_name_set=True)]
        ),
    ).model_copy(update={"attribution_status": "conflicted"})

    projection = reduce_state((initial, conflicted)).sessions[0]

    assert projection.values[f"games/{GAME_ID}/map_name"].value == "Before"
    assert projection.values[f"games/{GAME_ID}/map_name"].status == "conflicted"
    assert projection.trusted is False


def test_unconfirmed_session_is_not_merged_and_replay_is_deterministic() -> None:
    confirmed = _event(
        "confirmed",
        1,
        patch=_full_patch(_game(GAME_ID, teams=[])),
    )
    uncertain = _event(
        "uncertain",
        2,
        patch=_full_patch(_game(OTHER_GAME_ID, teams=[])),
        session_key=None,
        session_status="ambiguous",
    )

    first = reduce_state((confirmed, uncertain))
    second = reduce_state((confirmed, uncertain))

    assert len(first.sessions) == 1
    assert first.sessions[0].memberships["games"] == (GAME_ID,)
    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    assert any(item.code == "unconfirmed_session_state_skipped" for item in first.diagnostics)
