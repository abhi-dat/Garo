"""Incremental, read-only reader for compressed ability supplement JSONL."""

from __future__ import annotations

import io
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Literal, Mapping

import zstandard

from app.domain.models import Point3


_QUALITY_VALUES = {
    "ok",
    "gap_exceeded",
    "missing_before",
    "missing_after",
    "missing_both",
}


class AbilityReadError(Exception):
    """Raised when a compressed ability supplement cannot be streamed."""


@dataclass(frozen=True)
class AbilitySupplementRecord:
    """One bounded supplement record without retaining its raw JSON payload."""

    record_id: str | None
    series_id: str | None
    game_id: str | None
    grid_event_id: str | None
    player_id: str | None
    ability: str | None
    slot: str | None
    occurred_at: datetime | None
    in_grid: bool | None
    quality: Literal[
        "ok",
        "gap_exceeded",
        "missing_before",
        "missing_after",
        "missing_both",
        "unknown",
    ]
    position_xyz: Point3 | None
    position_status: Literal["usable", "unusable", "missing", "invalid", "unknown"]
    line_number: int
    diagnostics: tuple[str, ...] = ()


@dataclass(frozen=True)
class AbilityReaderDiagnostic:
    """Payload-free issue for a supplement line."""

    line_number: int
    code: str
    message: str


def read_ability_records(
    supplement_path: Path,
) -> Iterator[AbilitySupplementRecord | AbilityReaderDiagnostic]:
    """Yield one parsed supplement record at a time from a zstd JSONL file."""

    if not supplement_path.is_file():
        yield AbilityReaderDiagnostic(0, "supplement_not_found", "Supplement file does not exist.")
        return
    try:
        raw_stream = supplement_path.open("rb")
    except OSError as error:
        raise AbilityReadError("Could not open compressed supplement") from error

    try:
        with raw_stream:
            decompressor = zstandard.ZstdDecompressor()
            with decompressor.stream_reader(raw_stream) as compressed:
                with io.TextIOWrapper(compressed, encoding="utf-8") as text_stream:
                    for line_number, line in enumerate(text_stream, start=1):
                        if not line.strip():
                            yield AbilityReaderDiagnostic(
                                line_number,
                                "blank_supplement_line",
                                "Supplement JSONL line is blank.",
                            )
                            continue
                        try:
                            value = json.loads(line)
                        except json.JSONDecodeError:
                            yield AbilityReaderDiagnostic(
                                line_number,
                                "malformed_supplement_json",
                                "Supplement line is not valid JSON.",
                            )
                            continue
                        if not isinstance(value, Mapping):
                            yield AbilityReaderDiagnostic(
                                line_number,
                                "invalid_supplement_record",
                                "Supplement line is not a JSON object.",
                            )
                            continue
                        yield _record(value, line_number)
    except (zstandard.ZstdError, UnicodeDecodeError, OSError) as error:
        raise AbilityReadError("Could not stream/decode compressed supplement") from error


def _record(value: Mapping[str, object], line_number: int) -> AbilitySupplementRecord:
    diagnostics: list[str] = []
    timestamp = _timestamp(value.get("occurred_at"))
    if timestamp is None:
        diagnostics.append("invalid_timestamp")

    raw_quality = value.get("quality")
    quality = raw_quality if isinstance(raw_quality, str) and raw_quality in _QUALITY_VALUES else "unknown"
    if quality == "unknown":
        diagnostics.append("unknown_quality")

    in_grid = value.get("in_grid") if isinstance(value.get("in_grid"), bool) else None
    if in_grid is None:
        diagnostics.append("invalid_in_grid_flag")

    position, position_status = _position(value.get("interpolated"))
    if position_status == "usable" and (quality != "ok" or in_grid is False):
        position_status = "unusable"
    if position_status in ("missing", "invalid"):
        diagnostics.append(f"position_{position_status}")
    elif position_status == "unusable":
        diagnostics.append("position_quality_unusable")

    return AbilitySupplementRecord(
        record_id=_text(value.get("id") or value.get("supplement_id")),
        series_id=_text(value.get("series_id")),
        game_id=_text(value.get("game_id")),
        grid_event_id=_text(value.get("grid_event_id")),
        player_id=_text(value.get("player_id")),
        ability=_text(value.get("ability")),
        slot=_text(value.get("slot")),
        occurred_at=timestamp,
        in_grid=in_grid,
        quality=quality,
        position_xyz=position,
        position_status=position_status,
        line_number=line_number,
        diagnostics=tuple(diagnostics),
    )


def _position(
    value: object,
) -> tuple[Point3 | None, Literal["usable", "unusable", "missing", "invalid", "unknown"]]:
    if not isinstance(value, Mapping):
        return None, "missing"
    position = value.get("position")
    if not isinstance(position, Mapping):
        return None, "missing"
    coordinates = tuple(position.get(axis) for axis in ("x", "y", "z"))
    if any(
        isinstance(component, bool)
        or not isinstance(component, (int, float))
        or not math.isfinite(float(component))
        for component in coordinates
    ):
        return None, "invalid"
    try:
        point = Point3(
            x=float(coordinates[0]),
            y=float(coordinates[1]),
            z=float(coordinates[2]),
        )
    except ValueError:
        return None, "invalid"
    return point, "usable"


def _timestamp(value: object) -> datetime | None:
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
    normalized = value.strip()
    return normalized or None
