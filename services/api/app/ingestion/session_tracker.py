"""Evidence-based feed-session detection and sequence validation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping

from .grid_reader import EnvelopeRecord


@dataclass(frozen=True)
class SessionContext:
    """Session attribution attached to one envelope/event."""

    session_key: str | None
    session_ordinal: int | None
    status: str
    metadata_session: str | None = None


@dataclass(frozen=True)
class SessionDiagnostic:
    """A session or sequence integrity issue."""

    line_number: int
    code: str
    message: str


class SessionTracker:
    """Detect sessions only from documented feed start/end boundary events."""

    def __init__(
        self,
        series_id: str,
        metadata_session_labels: Iterable[str] = (),
    ) -> None:
        self.series_id = series_id
        self.metadata_session_labels = tuple(metadata_session_labels)
        self.active_ordinal: int | None = None
        self.confirmed_sessions: dict[int, str] = {}
        self._last_sequence: int | None = None
        self.diagnostics: list[SessionDiagnostic] = []

    def process(self, envelope: EnvelopeRecord) -> SessionContext:
        """Assign one envelope to a confirmed, ambiguous, or unknown session."""

        event_types = tuple(
            event.get("type")
            for event in envelope.events
            if isinstance(event, Mapping)
        )
        has_start = "grid-started-feed" in event_types
        has_end = "grid-ended-feed" in event_types

        if has_start:
            if self.active_ordinal is not None:
                self.diagnostics.append(
                    SessionDiagnostic(
                        envelope.line_number,
                        "nested_feed_start",
                        "A feed start occurred while a session was already active.",
                    )
                )
                if has_end:
                    return self._ambiguous(envelope)
                context = SessionContext(
                    session_key=self.confirmed_sessions.get(self.active_ordinal),
                    session_ordinal=self.active_ordinal,
                    status="ambiguous",
                    metadata_session=(
                        self.metadata_session_labels[self.active_ordinal - 1]
                        if self.active_ordinal <= len(self.metadata_session_labels)
                        else None
                    ),
                )
            else:
                ordinal = len(self.confirmed_sessions) + 1
                session_key = f"{self.series_id}:session:{ordinal}"
                metadata = (
                    self.metadata_session_labels[ordinal - 1]
                    if 0 < ordinal <= len(self.metadata_session_labels)
                    else None
                )
                if (
                    len(self.metadata_session_labels) not in (0, ordinal)
                    and ordinal > len(self.metadata_session_labels)
                ):
                    self.diagnostics.append(
                        SessionDiagnostic(
                            envelope.line_number,
                            "metadata_session_mismatch",
                            "Feed session count conflicts with metadata session labels.",
                        )
                    )
                self.active_ordinal = ordinal
                self.confirmed_sessions[ordinal] = session_key
                context = SessionContext(
                    session_key=session_key,
                    session_ordinal=ordinal,
                    status="confirmed",
                    metadata_session=metadata,
                )
        elif self.active_ordinal is not None:
            ordinal = self.active_ordinal
            session_key = self.confirmed_sessions[ordinal]
            context = SessionContext(
                session_key=session_key,
                session_ordinal=ordinal,
                status="confirmed",
                metadata_session=(
                    self.metadata_session_labels[ordinal - 1]
                    if ordinal <= len(self.metadata_session_labels)
                    else None
                ),
            )
        else:
            context = SessionContext(
                session_key=None,
                session_ordinal=None,
                status="unknown",
            )

        if envelope.sequence_number is not None:
            if (
                self._last_sequence is not None
                and envelope.sequence_number < self._last_sequence
                and not has_start
            ):
                self.diagnostics.append(
                    SessionDiagnostic(
                        envelope.line_number,
                        "sequence_reset_without_boundary",
                        "Sequence decreased without a documented feed start boundary.",
                    )
                )
            if context.status == "confirmed":
                self._last_sequence = envelope.sequence_number
            elif not has_start:
                self._last_sequence = envelope.sequence_number

        if has_end:
            if self.active_ordinal is None:
                self.diagnostics.append(
                    SessionDiagnostic(
                        envelope.line_number,
                        "unmatched_feed_end",
                        "A feed end occurred without an active confirmed start.",
                    )
                )
                context = SessionContext(
                    session_key=None,
                    session_ordinal=None,
                    status="ambiguous",
                )
            else:
                self.active_ordinal = None
                self._last_sequence = None

        if has_start and has_end:
            self.diagnostics.append(
                SessionDiagnostic(
                    envelope.line_number,
                    "contradictory_feed_boundary",
                    "A start and end boundary appeared in the same envelope.",
                )
            )
            context = SessionContext(
                session_key=context.session_key,
                session_ordinal=context.session_ordinal,
                status="ambiguous",
                metadata_session=context.metadata_session,
            )

        return context

    def _ambiguous(self, envelope: EnvelopeRecord) -> SessionContext:
        if self.active_ordinal is not None:
            ordinal = self.active_ordinal
            session_key = self.confirmed_sessions.get(ordinal)
        else:
            session_key = None
            ordinal = None
        self.diagnostics.append(
            SessionDiagnostic(
                envelope.line_number,
                "ambiguous_feed_boundaries",
                "Feed start/end boundaries cannot be attributed safely.",
            )
        )
        return SessionContext(
            session_key=session_key,
            session_ordinal=ordinal,
            status="ambiguous",
        )
