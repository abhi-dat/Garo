"""Position and coordinate transformation domain models."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Literal

from pydantic import Field, field_validator, model_validator

from .event import SourceRef, StrictModel


class Point2(StrictModel):
    """Finite two-dimensional coordinate."""

    x: float
    y: float

    @field_validator("x", "y")
    @classmethod
    def finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("coordinate must be finite")
        return value


class Point3(StrictModel):
    """Finite three-dimensional coordinate."""

    x: float
    y: float
    z: float

    @field_validator("x", "y", "z")
    @classmethod
    def finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("coordinate must be finite")
        return value


class MapBounds(StrictModel):
    """Game-specific finite playable extents in source game units."""

    min_x: float
    max_x: float
    min_y: float
    max_y: float

    @field_validator("min_x", "max_x", "min_y", "max_y")
    @classmethod
    def finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("map bounds must be finite")
        return value

    @model_validator(mode="after")
    def positive_spans(self) -> "MapBounds":
        if self.max_x <= self.min_x or self.max_y <= self.min_y:
            raise ValueError("map bounds must have positive x and y spans")
        return self


class CoordinateCalibration(StrictModel):
    """Versioned normalized-to-visual affine transform for a specific map."""

    map_name: str
    version: str
    matrix: tuple[float, float, float, float, float, float]

    @field_validator("matrix")
    @classmethod
    def finite_matrix(
        cls, value: tuple[float, float, float, float, float, float]
    ) -> tuple[float, float, float, float, float, float]:
        if any(not math.isfinite(component) for component in value):
            raise ValueError("calibration matrix must be finite")
        return value


class PositionSnapshot(StrictModel):
    """Observed point-in-time player position with raw and transformed forms."""

    player_ref: str
    game_id: str | None = None
    round_id: str | None = None
    session_key: str | None = None
    occurred_at: datetime
    raw_cm: Point2 | None = None
    bounds_normalized: Point2 | None = None
    visual_coordinate: Point2 | None = None
    calibration_version: str | None = None
    bounds_status: Literal["inside", "outside", "unavailable", "unknown"] = "unknown"
    observation_status: Literal[
        "observed", "missing", "invalid", "conflicted", "unattributed", "unknown"
    ] = "observed"
    sources: tuple[SourceRef, ...] = ()

    @field_validator("occurred_at")
    @classmethod
    def require_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must be timezone-aware")
        return value.astimezone(timezone.utc)

    @field_validator("player_ref")
    @classmethod
    def nonblank_player_ref(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("player_ref must not be blank")
        return value

    @model_validator(mode="after")
    def observed_requires_raw_or_explicit_status(self) -> "PositionSnapshot":
        if self.observation_status == "observed" and self.raw_cm is None:
            raise ValueError("observed positions must include raw_cm")
        return self


class CoordinateResult(StrictModel):
    """Transformation output; raw source coordinate is never altered."""

    raw_cm: Point2 | None
    bounds_normalized: Point2 | None
    visual_coordinate: Point2 | None = None
    calibration_version: str | None = None
    bounds_status: Literal["inside", "outside", "unavailable"] = "unavailable"
    coordinate_status: Literal["valid", "missing", "invalid"] = "valid"
    warnings: tuple[str, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def valid_coordinate_requires_raw(self) -> "CoordinateResult":
        if self.coordinate_status == "valid" and self.raw_cm is None:
            raise ValueError("valid coordinate results must preserve raw_cm")
        if self.coordinate_status != "valid" and (
            self.bounds_normalized is not None or self.visual_coordinate is not None
        ):
            raise ValueError("missing or invalid coordinates cannot be transformed")
        return self
