"""Incremental, read-only zstd JSONL envelope reader."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Mapping

import zstandard


class FeedReadError(Exception):
    """Raised for fatal feed read/decompression failures."""


@dataclass(frozen=True)
class EnvelopeDiagnostic:
    """A bounded, payload-free problem associated with one feed line."""

    line_number: int
    code: str
    message: str


@dataclass(frozen=True)
class EnvelopeRecord:
    """One transient envelope and its ordered source event objects."""

    envelope_id: str | None
    correlation_id: str | None
    occurred_at: datetime | None
    sequence_number: int | None
    series_id: str | None
    events: tuple[dict[str, object], ...]
    line_number: int
    diagnostics: tuple[EnvelopeDiagnostic, ...] = ()


def _utc_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _sequence(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def _envelope_diagnostics(
    envelope: Mapping[str, object],
    line_number: int,
) -> tuple[EnvelopeDiagnostic, ...]:
    diagnostics: list[EnvelopeDiagnostic] = []
    if _utc_timestamp(envelope.get("occurredAt")) is None:
        diagnostics.append(
            EnvelopeDiagnostic(
                line_number,
                "invalid_timestamp",
                "Envelope timestamp is missing or invalid.",
            )
        )
    if _sequence(envelope.get("sequenceNumber")) is None:
        diagnostics.append(
            EnvelopeDiagnostic(
                line_number,
                "invalid_sequence",
                "Envelope sequence number is missing or invalid.",
            )
        )
    events = envelope.get("events")
    if not isinstance(events, list):
        diagnostics.append(
            EnvelopeDiagnostic(
                line_number,
                "invalid_events",
                "Envelope events member is missing or not an array.",
            )
        )
    elif any(not isinstance(event, dict) for event in events):
        diagnostics.append(
            EnvelopeDiagnostic(
                line_number,
                "invalid_event_object",
                "One or more event objects are not JSON objects.",
            )
        )
    return tuple(diagnostics)


def read_envelopes(feed_path: Path) -> Iterator[EnvelopeRecord | EnvelopeDiagnostic]:
    """Yield one envelope at a time from a zstd-compressed UTF-8 JSONL file."""

    feed_path = feed_path.expanduser()
    if not feed_path.is_file():
        yield EnvelopeDiagnostic(0, "feed_not_found", "Feed file does not exist.")
        return

    try:
        raw_stream = feed_path.open("rb")
    except OSError as error:
        raise FeedReadError("Could not open compressed feed") from error

    try:
        with raw_stream:
            decompressor = zstandard.ZstdDecompressor()
            with decompressor.stream_reader(raw_stream) as compressed:
                with io.TextIOWrapper(compressed, encoding="utf-8") as text_stream:
                    for line_number, line in enumerate(text_stream, start=1):
                        if not line.strip():
                            yield EnvelopeDiagnostic(
                                line_number,
                                "blank_line",
                                "JSONL line is blank.",
                            )
                            continue
                        try:
                            parsed = json.loads(line)
                        except json.JSONDecodeError:
                            yield EnvelopeDiagnostic(
                                line_number,
                                "malformed_json",
                                "JSONL line is not valid JSON.",
                            )
                            continue
                        if not isinstance(parsed, dict):
                            yield EnvelopeDiagnostic(
                                line_number,
                                "invalid_envelope",
                                "Decoded JSON line is not an envelope object.",
                            )
                            continue

                        events = parsed.get("events")
                        valid_events = (
                            tuple(event for event in events if isinstance(event, dict))
                            if isinstance(events, list)
                            else ()
                        )
                        yield EnvelopeRecord(
                            envelope_id=_text(parsed.get("id")),
                            correlation_id=_text(
                                parsed.get("correlationId")
                                or parsed.get("correlation_id")
                            ),
                            occurred_at=_utc_timestamp(parsed.get("occurredAt")),
                            sequence_number=_sequence(parsed.get("sequenceNumber")),
                            series_id=_text(
                                parsed.get("seriesId")
                                or parsed.get("series_id")
                            ),
                            events=valid_events,
                            line_number=line_number,
                            diagnostics=_envelope_diagnostics(parsed, line_number),
                        )
    except (zstandard.ZstdError, UnicodeDecodeError, OSError) as error:
        raise FeedReadError("Could not stream/decode compressed feed") from error
