"""Synthetic-only tests for coordinate normalization and visual calibration."""

from __future__ import annotations

from app.domain.models import CoordinateCalibration, MapBounds, Point2
from app.reconstruction.coordinates import transform_coordinates


BOUNDS = MapBounds(min_x=-100.0, max_x=300.0, min_y=50.0, max_y=250.0)


def test_bounds_corners_normalize_and_keep_raw_coordinates() -> None:
    low = Point2(x=-100.0, y=50.0)
    high = Point2(x=300.0, y=250.0)

    low_result = transform_coordinates(low, BOUNDS)
    high_result = transform_coordinates(high, BOUNDS)

    assert low_result.raw_cm is low
    assert low_result.bounds_normalized == Point2(x=0.0, y=0.0)
    assert high_result.raw_cm is high
    assert high_result.bounds_normalized == Point2(x=1.0, y=1.0)
    assert low_result.bounds_status == high_result.bounds_status == "inside"
    assert low_result.visual_coordinate is None


def test_out_of_bounds_is_flagged_and_never_clamped() -> None:
    raw = Point2(x=-120.0, y=270.0)

    result = transform_coordinates(raw, BOUNDS)

    assert result.raw_cm == raw
    assert result.bounds_normalized == Point2(x=-0.05, y=1.1)
    assert result.bounds_status == "outside"
    assert result.visual_coordinate is None


def test_versioned_affine_calibration_can_rotate_flip_scale_and_translate() -> None:
    calibration = CoordinateCalibration(
        map_name="Synthetic Map",
        version="calibration-v3",
        matrix=(0.0, -1.0, 1.0, 0.0, 10.0, 20.0),
    )

    result = transform_coordinates(
        Point2(x=100.0, y=150.0),
        BOUNDS,
        calibration=calibration,
        map_name="Synthetic Map",
    )

    assert result.bounds_normalized == Point2(x=0.5, y=0.5)
    assert result.visual_coordinate == Point2(x=9.5, y=20.5)
    assert result.calibration_version == "calibration-v3"
    assert result.raw_cm == Point2(x=100.0, y=150.0)


def test_calibration_for_another_map_is_not_applied() -> None:
    calibration = CoordinateCalibration(
        map_name="Different Synthetic Map",
        version="calibration-v1",
        matrix=(1.0, 0.0, 0.0, 1.0, 0.0, 0.0),
    )

    result = transform_coordinates(
        Point2(x=100.0, y=150.0),
        BOUNDS,
        calibration=calibration,
        map_name="Synthetic Map",
    )

    assert result.bounds_normalized == Point2(x=0.5, y=0.5)
    assert result.visual_coordinate is None
    assert result.calibration_version is None
    assert "visual-calibration-map-mismatch" in result.warnings


def test_invalid_or_missing_bounds_leave_normalization_unavailable() -> None:
    raw = Point2(x=1.0, y=2.0)

    missing = transform_coordinates(raw, None)
    degenerate = transform_coordinates(
        raw,
        {"min_x": 2.0, "max_x": 2.0, "min_y": 0.0, "max_y": 10.0},
    )
    non_finite = transform_coordinates(
        raw,
        {"min_x": 0.0, "max_x": float("inf"), "min_y": 0.0, "max_y": 10.0},
    )

    for result in (missing, degenerate, non_finite):
        assert result.raw_cm == raw
        assert result.bounds_normalized is None
        assert result.visual_coordinate is None
        assert result.bounds_status == "unavailable"
    assert missing.warnings == ("map-bounds-missing",)
    assert degenerate.warnings == ("map-bounds-invalid",)


def test_missing_and_invalid_raw_coordinates_are_unavailable() -> None:
    missing = transform_coordinates(None, BOUNDS)
    invalid = transform_coordinates({"x": float("nan"), "y": 2.0}, BOUNDS)

    assert missing.coordinate_status == "missing"
    assert invalid.coordinate_status == "invalid"
    assert missing.raw_cm is invalid.raw_cm is None
    assert missing.bounds_normalized is invalid.bounds_normalized is None
    assert missing.bounds_status == invalid.bounds_status == "unavailable"
