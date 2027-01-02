"""Raw-preserving bounds normalization and optional visual calibration."""

from __future__ import annotations

import math
from collections.abc import Mapping

from pydantic import ValidationError

from app.domain.models import (
    CoordinateCalibration,
    CoordinateResult,
    MapBounds,
    Point2,
)


def transform_coordinates(
    raw_cm: Point2 | Mapping[str, object] | None,
    bounds: MapBounds | Mapping[str, object] | None,
    *,
    calibration: CoordinateCalibration | None = None,
    map_name: str | None = None,
) -> CoordinateResult:
    """Return mathematical normalized coordinates and optional calibrated coordinates."""

    raw = _point(raw_cm)
    if raw_cm is None:
        return CoordinateResult(
            raw_cm=None,
            bounds_normalized=None,
            coordinate_status="missing",
            warnings=("position-missing",),
        )
    if raw is None:
        return CoordinateResult(
            raw_cm=None,
            bounds_normalized=None,
            coordinate_status="invalid",
            warnings=("position-invalid",),
        )

    parsed_bounds = _bounds(bounds)
    if parsed_bounds is None:
        warning = "map-bounds-missing" if bounds is None else "map-bounds-invalid"
        return CoordinateResult(
            raw_cm=raw,
            bounds_normalized=None,
            bounds_status="unavailable",
            warnings=(warning,),
        )

    nx = (raw.x - parsed_bounds.min_x) / (parsed_bounds.max_x - parsed_bounds.min_x)
    ny = (raw.y - parsed_bounds.min_y) / (parsed_bounds.max_y - parsed_bounds.min_y)
    normalized = Point2(x=nx, y=ny)
    inside = (
        parsed_bounds.min_x <= raw.x <= parsed_bounds.max_x
        and parsed_bounds.min_y <= raw.y <= parsed_bounds.max_y
    )
    warnings: list[str] = []
    visual: Point2 | None = None
    calibration_version: str | None = None
    if calibration is not None:
        if map_name is None or calibration.map_name != map_name:
            warnings.append("visual-calibration-map-mismatch")
        else:
            visual = _apply_calibration(normalized, calibration)
            if visual is None:
                warnings.append("visual-calibration-result-invalid")
            else:
                calibration_version = calibration.version

    if not inside:
        warnings.append("position-outside-playable-bounds")
    return CoordinateResult(
        raw_cm=raw,
        bounds_normalized=normalized,
        visual_coordinate=visual,
        calibration_version=calibration_version,
        bounds_status="inside" if inside else "outside",
        warnings=tuple(warnings),
    )


def _point(value: Point2 | Mapping[str, object] | None) -> Point2 | None:
    if value is None:
        return None
    if isinstance(value, Point2):
        return value
    try:
        return Point2.model_validate(value)
    except (ValidationError, TypeError, ValueError):
        return None


def _bounds(
    value: MapBounds | Mapping[str, object] | None,
) -> MapBounds | None:
    if value is None:
        return None
    if isinstance(value, MapBounds):
        return value
    try:
        return MapBounds.model_validate(value)
    except (ValidationError, TypeError, ValueError):
        return None


def _apply_calibration(
    point: Point2,
    calibration: CoordinateCalibration,
) -> Point2 | None:
    a, b, c, d, tx, ty = calibration.matrix
    x = a * point.x + b * point.y + tx
    y = c * point.x + d * point.y + ty
    if not math.isfinite(x) or not math.isfinite(y):
        return None
    return Point2(x=x, y=y)
