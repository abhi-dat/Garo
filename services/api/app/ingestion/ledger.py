"""Duplicate and reversal evidence ledger for normalized source events."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from app.domain.models import NormalizedEvent


@dataclass(frozen=True)
class LedgerDiagnostic:
    """Payload-free duplicate or reversal ledger status."""

    code: str
    message: str


@dataclass(frozen=True)
class LedgerResult:
    """Result of adding one normalized event to the transient ledger."""

    status: str
    event: NormalizedEvent | None
    diagnostic: LedgerDiagnostic | None = None


class DuplicateReversalLedger:
    """Session-scoped duplicate ledger; reversal evidence is never applied."""

    def __init__(self) -> None:
        self._first_events: dict[tuple[str, str], NormalizedEvent] = {}
        self.identical_duplicate_count = 0
        self.conflicting_duplicate_keys: set[tuple[str, str]] = set()
        self._quarantined_events: dict[
            tuple[str, str], list[NormalizedEvent]
        ] = {}
        self.reversal_events: list[NormalizedEvent] = []

    def submit(self, event: NormalizedEvent) -> LedgerResult:
        key = (
            event.session_key or "unknown-session",
            event.event_id,
        )
        if "!" in event.event_type:
            self.reversal_events.append(event)

        existing = self._first_events.get(key)
        if existing is None:
            self._first_events[key] = event
            return LedgerResult(status="first", event=event)

        if key in self.conflicting_duplicate_keys:
            self._quarantined_events.setdefault(key, []).append(event)
            return LedgerResult(
                status="conflicting",
                event=None,
                diagnostic=LedgerDiagnostic(
                    "conflicting_duplicate",
                    "Additional conflicting source event occurrences were quarantined.",
                ),
            )

        if self._fingerprint(existing) == self._fingerprint(event):
            self.identical_duplicate_count += 1
            return LedgerResult(
                status="identical",
                event=None,
                diagnostic=LedgerDiagnostic(
                    "identical_duplicate",
                    "Identical duplicate source event ignored after the first occurrence.",
                ),
            )

        self.conflicting_duplicate_keys.add(key)
        self._quarantined_events[key] = [existing, event]
        return LedgerResult(
            status="conflicting",
            event=None,
            diagnostic=LedgerDiagnostic(
                "conflicting_duplicate",
                "Conflicting source event occurrences were quarantined.",
            ),
        )

    @staticmethod
    def _fingerprint(event: NormalizedEvent) -> tuple[object, ...]:
        return (
            event.event_id,
            event.event_type,
            event.occurred_at,
            event.series_id,
            event.actor.model_dump(mode="json") if event.actor else None,
            event.action,
            event.target.model_dump(mode="json") if event.target else None,
            event.game_id,
            event.round_id,
            event.attribution_status,
            event.payload,
            event.state_patch.model_dump(mode="json") if event.state_patch else None,
            event.state_patch_source,
            event.reversal_of_event_id,
            event.reversal_status,
        )

    def first_events(self) -> Iterable[NormalizedEvent]:
        return tuple(
            event
            for key, event in self._first_events.items()
            if key not in self.conflicting_duplicate_keys
        )

    def quarantined_events(self) -> Iterable[NormalizedEvent]:
        """Return every interpretation of conflicted IDs, never a preferred one."""

        return tuple(
            event
            for key in sorted(self._quarantined_events)
            for event in self._quarantined_events[key]
        )
