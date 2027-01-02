"""Deterministic, session-bound timeline projection and cursor pagination."""

from __future__ import annotations

import base64
import hmac
import hashlib
import json
import secrets
from dataclasses import dataclass
from typing import Iterable

from app.domain.models import (
    AbilityCast,
    NormalizedEvent,
    PositionSnapshot,
    ReconstructionDiagnostic,
    TimelineEntry,
    TimelinePage,
)


_GAME_LIFECYCLE = {
    "series-started-game",
    "series-ended-game",
    "team-won-game",
}
_ROUND_LIFECYCLE = {
    "game-started-round",
    "game-ended-round",
    "team-won-round",
}
_KINDS = {
    "event",
    "kill",
    "damage",
    "spike",
    "position",
    "ability_cast",
    "game_lifecycle",
    "round_lifecycle",
}
_MAX_LIMIT = 500
_CURSOR_KEY = secrets.token_bytes(32)


class TimelineError(ValueError):
    """Raised when timeline filters or a continuation cursor are invalid."""


@dataclass(frozen=True)
class TimelineProjection:
    """One bounded page and diagnostics from building its session timeline."""

    page: TimelinePage
    diagnostics: tuple[ReconstructionDiagnostic, ...]


def build_timeline_page(
    events: Iterable[NormalizedEvent],
    positions: Iterable[PositionSnapshot],
    ability_casts: Iterable[AbilityCast],
    *,
    game_id: str,
    round_id: str | None = None,
    kind: str | None = None,
    session_id: str | None = None,
    available_sessions: Iterable[str] = (),
    cursor: str | None = None,
    limit: int = 100,
) -> TimelineProjection:
    """Build a stable page without imposing order across uncertain sessions."""

    if limit < 1 or limit > _MAX_LIMIT:
        raise TimelineError(f"limit must be between 1 and {_MAX_LIMIT}")
    if kind is not None and kind not in _KINDS:
        raise TimelineError("kind is not a supported timeline filter")

    event_list = tuple(events)
    position_list = tuple(positions)
    cast_list = tuple(ability_casts)
    entries, diagnostics = _entries(event_list, position_list, cast_list, game_id)
    all_sessions = sorted(
        {entry.session_key for entry in entries} | set(available_sessions)
    )
    if session_id is not None:
        if session_id not in all_sessions:
            raise TimelineError("session_id does not match this game's sessions")
        selected_session = session_id
    elif len(all_sessions) == 1:
        selected_session = all_sessions[0]
    elif not all_sessions:
        selected_session = None
    else:
        raise TimelineError("session_id is required when the game spans multiple sessions")

    filtered = [
        entry
        for entry in entries
        if (selected_session is None or entry.session_key == selected_session)
        and (round_id is None or _entry_round_id(entry, event_list) == round_id)
        and (kind is None or _entry_kind(entry, event_list) == kind)
    ]
    filtered.sort(key=_entry_order)
    filter_key = _filter_key(selected_session, round_id, kind)
    offset = _decode_cursor(cursor, selected_session, filter_key) if cursor else 0
    if offset > len(filtered):
        raise TimelineError("cursor is beyond the end of the filtered timeline")
    page_entries = tuple(filtered[offset : offset + limit])
    page_refs = {entry.canonical_ref for entry in page_entries}
    position_records = tuple(
        position
        for position in position_list
        if _position_ref(position) in page_refs
    )
    ability_cast_records = tuple(
        cast
        for index, cast in enumerate(cast_list)
        if _ability_cast_ref(cast, index) in page_refs
    )
    next_offset = offset + len(page_entries)
    next_cursor = (
        _encode_cursor(selected_session, next_offset, filter_key)
        if next_offset < len(filtered)
        else None
    )
    return TimelineProjection(
        page=TimelinePage(
            entries=page_entries,
            position_records=position_records,
            ability_cast_records=ability_cast_records,
            next_cursor=next_cursor,
            session_keys=(selected_session,) if selected_session else (),
            global_order_status=_global_order_status(entries, all_sessions),
        ),
        diagnostics=tuple(diagnostics),
    )


def _entries(
    events: Iterable[NormalizedEvent],
    positions: Iterable[PositionSnapshot],
    ability_casts: Iterable[AbilityCast],
    game_id: str,
) -> tuple[list[TimelineEntry], list[ReconstructionDiagnostic]]:
    event_list = tuple(events)
    entries: list[TimelineEntry] = []
    diagnostics: list[ReconstructionDiagnostic] = []

    for event in event_list:
        if event.game_id != game_id or event.session_status != "confirmed" or not event.session_key:
            continue
        if event.event_type in _GAME_LIFECYCLE:
            entry_type = "game_lifecycle"
        elif event.event_type in _ROUND_LIFECYCLE:
            entry_type = "round_lifecycle"
        else:
            entry_type = "event"
        canonical_ref = f"event:{event.event_id}"
        entries.append(
            TimelineEntry(
                entry_id=_entry_id(event.session_key, canonical_ref, event.event_index),
                entry_type=entry_type,
                occurred_at=event.occurred_at,
                session_key=event.session_key,
                session_sequence=event.sequence_number,
                event_index=event.event_index,
                canonical_ref=canonical_ref,
                source_event_id=event.event_id,
                uncertain_order=(
                    event.sequence_number is None or event.event_index is None
                ),
            )
        )

    for position in positions:
        if (
            position.game_id != game_id
            or position.session_key is None
            or not any(
                event.session_key == position.session_key
                and event.event_id == source.event_id
                for event in event_list
                for source in position.sources
            )
        ):
            continue
        source = position.sources[0] if position.sources else None
        canonical_ref = (
            f"position:{source.event_id}:{position.player_ref}"
            if source is not None
            else f"position:{position.session_key}:{position.player_ref}:{position.occurred_at.isoformat()}"
        )
        entries.append(
            TimelineEntry(
                entry_id=_entry_id(
                    position.session_key,
                    canonical_ref,
                    source.event_index if source else None,
                ),
                entry_type="position",
                occurred_at=position.occurred_at,
                session_key=position.session_key,
                session_sequence=source.sequence_number if source else None,
                event_index=source.event_index if source else None,
                canonical_ref=canonical_ref,
                source_event_id=source.event_id if source else None,
                uncertain_order=(
                    source is None
                    or source.sequence_number is None
                    or source.event_index is None
                ),
            )
        )

    for index, cast in enumerate(ability_casts):
        if cast.game_id != game_id or cast.session_key is None or cast.occurred_at is None:
            continue
        source = cast.sources[0] if cast.sources else None
        source_id = cast.supplement_source_id or f"record-{index}"
        canonical_ref = f"ability_cast:{source_id}"
        entries.append(
            TimelineEntry(
                entry_id=_entry_id(
                    cast.session_key,
                    canonical_ref,
                    source.event_index if source else None,
                ),
                entry_type="ability_cast",
                occurred_at=cast.occurred_at,
                session_key=cast.session_key,
                session_sequence=source.sequence_number if source else None,
                event_index=source.event_index if source else None,
                canonical_ref=canonical_ref,
                source_event_id=source.event_id if source else cast.cast_event_id,
                uncertain_order=(
                    source is None
                    or source.sequence_number is None
                    or source.event_index is None
                ),
            )
        )

    by_session: dict[str, list[NormalizedEvent]] = {}
    for event in event_list:
        if (
            event.game_id == game_id
            and event.session_status == "confirmed"
            and event.session_key
            and event.sequence_number is not None
        ):
            by_session.setdefault(event.session_key, []).append(event)
    for session_key, session_events in by_session.items():
        by_sequence = sorted(
            session_events,
            key=lambda item: (
                item.sequence_number if item.sequence_number is not None else -1,
                item.event_index if item.event_index is not None else -1,
            ),
        )
        for previous, current in zip(by_sequence, by_sequence[1:]):
            if current.occurred_at < previous.occurred_at:
                diagnostics.append(
                    ReconstructionDiagnostic(
                        code="timeline_timestamp_sequence_inversion",
                        severity="warning",
                        scope="timeline",
                        scope_id=session_key,
                        source_event_ids=(previous.event_id, current.event_id),
                        message="Timestamp order conflicts with session-local sequence order.",
                    )
                )
    return entries, diagnostics


def _entry_order(entry: TimelineEntry) -> tuple[object, ...]:
    return (
        entry.occurred_at,
        entry.session_sequence if entry.session_sequence is not None else 2**63,
        entry.event_index if entry.event_index is not None else 2**63,
        entry.entry_id,
    )


def _entry_id(session_key: str, canonical_ref: str, event_index: int | None) -> str:
    stable = f"{session_key}\0{canonical_ref}\0{event_index}".encode("utf-8")
    return hashlib.sha256(stable).hexdigest()[:32]


def _position_ref(position: PositionSnapshot) -> str:
    source = position.sources[0] if position.sources else None
    if source is not None:
        return f"position:{source.event_id}:{position.player_ref}"
    return (
        f"position:{position.session_key}:{position.player_ref}:"
        f"{position.occurred_at.isoformat()}"
    )


def _ability_cast_ref(cast: AbilityCast, index: int) -> str:
    source_id = cast.supplement_source_id or f"record-{index}"
    return f"ability_cast:{source_id}"


def _entry_round_id(
    entry: TimelineEntry,
    events: Iterable[NormalizedEvent],
) -> str | None:
    if entry.source_event_id is None:
        return None
    for event in events:
        if (
            event.event_id == entry.source_event_id
            and event.session_key == entry.session_key
        ):
            return event.round_id
    return None


def _entry_kind(entry: TimelineEntry, events: Iterable[NormalizedEvent]) -> str:
    if entry.entry_type != "event":
        return entry.entry_type
    if entry.source_event_id is None:
        return "event"
    event_type = next(
        (
            event.event_type
            for event in events
            if event.event_id == entry.source_event_id
            and event.session_key == entry.session_key
        ),
        "",
    ).lower()
    if "kill" in event_type or "eliminat" in event_type:
        return "kill"
    if "damage" in event_type:
        return "damage"
    if "spike" in event_type:
        return "spike"
    return "event"


def _filter_key(
    session_id: str | None,
    round_id: str | None,
    kind: str | None,
) -> str:
    payload = json.dumps(
        [session_id, round_id, kind],
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _encode_cursor(
    session_id: str | None,
    offset: int,
    filter_key: str,
) -> str:
    payload = json.dumps(
        {"v": 1, "s": session_id, "o": offset, "f": filter_key},
        separators=(",", ":"),
    ).encode("utf-8")
    signature = hmac.new(_CURSOR_KEY, payload, hashlib.sha256).digest()[:16]
    return (
        base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
        + "."
        + base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
    )


def _decode_cursor(
    cursor: str,
    session_id: str | None,
    filter_key: str,
) -> int:
    try:
        if len(cursor) > 1024:
            raise ValueError
        encoded_payload, encoded_signature = cursor.split(".", maxsplit=1)
        payload = base64.urlsafe_b64decode(
            (encoded_payload + "=" * (-len(encoded_payload) % 4)).encode("ascii")
        )
        signature = base64.urlsafe_b64decode(
            (encoded_signature + "=" * (-len(encoded_signature) % 4)).encode("ascii")
        )
        expected = hmac.new(_CURSOR_KEY, payload, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(signature, expected):
            raise ValueError
        value = json.loads(payload)
    except (ValueError, UnicodeError, json.JSONDecodeError):
        raise TimelineError("cursor is malformed") from None
    if (
        not isinstance(value, dict)
        or value.get("v") != 1
        or value.get("s") != session_id
        or value.get("f") != filter_key
        or not isinstance(value.get("o"), int)
        or isinstance(value.get("o"), bool)
        or value["o"] < 0
    ):
        raise TimelineError("cursor does not match this session and filter")
    return value["o"]


def _global_order_status(
    entries: list[TimelineEntry],
    session_keys: list[str],
) -> str:
    if len(session_keys) <= 1:
        return "session_bound"
    ranges: list[tuple[object, object]] = []
    for session_key in session_keys:
        timestamps = [
            entry.occurred_at
            for entry in entries
            if entry.session_key == session_key
        ]
        if not timestamps:
            return "partial"
        ranges.append((min(timestamps), max(timestamps)))
    ranges.sort()
    if all(left[1] < right[0] for left, right in zip(ranges, ranges[1:])):
        return "established"
    return "ambiguous"
