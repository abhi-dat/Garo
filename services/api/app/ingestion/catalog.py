"""Safe resolution of GRID series and game catalog entries."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Iterable, Mapping

from app.domain.models import Match


class CatalogError(Exception):
    """Raised when catalog metadata cannot be resolved safely and uniquely."""


@dataclass(frozen=True)
class CatalogResolution:
    """Only the declared source paths and selected-game metadata."""

    series_id: str
    game_id: str
    map_names: tuple[str, ...]
    metadata_session_labels: tuple[str, ...]
    feed_path: Path
    supplement_path: Path | None


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _csv_rows(path: Path, label: str) -> Iterable[dict[str, str]]:
    try:
        with path.open("r", encoding="utf-8", newline="") as stream:
            reader = csv.DictReader(stream)
            if not reader.fieldnames:
                raise CatalogError(f"Catalog file has no header: {label}")
            yield from reader
    except CatalogError:
        raise
    except (OSError, UnicodeError, csv.Error) as error:
        raise CatalogError(f"Could not read catalog file: {label}") from error


def _reject_unsafe_relative_path(value: str) -> None:
    if "\x00" in value:
        raise CatalogError("Catalog path contains a null byte")
    posix = PurePosixPath(value)
    windows = PureWindowsPath(value)
    if posix.is_absolute() or windows.is_absolute() or windows.drive:
        raise CatalogError("Catalog declared an absolute path")
    if ".." in posix.parts or ".." in windows.parts:
        raise CatalogError("Catalog declared a traversal path")
    if value.startswith("\\") or value.startswith("/"):
        raise CatalogError("Catalog declared an absolute path")


def _declared_path(
    data_root: Path,
    row: Mapping[str, str],
    field_name: str,
    *,
    required: bool,
) -> Path | None:
    declared = _text(row.get(field_name))
    if declared is None:
        if required:
            raise CatalogError(f"Catalog field {field_name!r} is missing")
        return None
    _reject_unsafe_relative_path(declared)
    root = data_root.resolve()
    candidate = (root / declared).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as error:
        raise CatalogError("Catalog path resolves outside the data root") from error
    if not candidate.is_file():
        if required:
            raise CatalogError(f"Declared catalog file does not exist: {field_name}")
        return None
    return candidate


def resolve_catalog(
    data_root: Path,
    series_id: str,
    game_id: str,
) -> CatalogResolution:
    """Resolve and validate only the requested series/game catalog entries."""

    series_id = series_id.strip()
    game_id = game_id.strip()
    if not series_id or not game_id:
        raise CatalogError("Series ID and game ID must not be blank")

    root = data_root.expanduser().resolve()
    if not root.is_dir():
        raise CatalogError("Configured GRID data root does not exist")

    series_rows = [
        row
        for row in _csv_rows(root / "val" / "series.csv", "val/series.csv")
        if _text(row.get("series_id")) == series_id
    ]
    if not series_rows:
        raise CatalogError("Selected series was not found")
    if len(series_rows) != 1:
        raise CatalogError("Selected series has ambiguous catalog rows")

    game_rows = []
    for row in _csv_rows(root / "meta" / "games.csv", "meta/games.csv"):
        if _text(row.get("title")) not in (None, "val"):
            continue
        if (
            _text(row.get("series_id")) == series_id
            and _text(row.get("game_id")) == game_id
        ):
            game_rows.append(row)
    if not game_rows:
        raise CatalogError("Selected game was not found")

    map_names = {
        map_name
        for row in game_rows
        if (map_name := _text(row.get("map") or row.get("map_name"))) is not None
    }
    if not map_names:
        raise CatalogError("Selected game has no map metadata")
    if len(map_names) != 1:
        raise CatalogError("Selected game has conflicting map metadata")

    session_labels = tuple(
        sorted(
            {
                session
                for row in game_rows
                if (
                    session := _text(
                        row.get("session")
                        or row.get("session_id")
                        or row.get("feed_session")
                    )
                )
                is not None
            }
        )
    )
    feed_path = _declared_path(
        root, series_rows[0], "file", required=True
    )
    supplement_path = _declared_path(
        root,
        series_rows[0],
        "ability_supplement",
        required=False,
    )
    assert feed_path is not None

    return CatalogResolution(
        series_id=series_id,
        game_id=game_id,
        map_names=tuple(sorted(map_names)),
        metadata_session_labels=session_labels,
        feed_path=feed_path,
        supplement_path=supplement_path,
    )


def resolve_match(data_root: Path, series_id: str) -> Match:
    """Return safe series metadata without exposing declared filesystem paths."""

    series_id = series_id.strip()
    root = data_root.expanduser().resolve()
    if not root.is_dir():
        raise CatalogError("Configured GRID data root does not exist")
    series_rows = [
        row
        for row in _csv_rows(root / "val" / "series.csv", "val/series.csv")
        if _text(row.get("series_id")) == series_id
    ]
    if not series_rows:
        raise CatalogError("Selected series was not found")
    if len(series_rows) != 1:
        raise CatalogError("Selected series has ambiguous catalog rows")
    _declared_path(root, series_rows[0], "file", required=True)
    game_ids: set[str] = set()
    for row in _csv_rows(root / "meta" / "games.csv", "meta/games.csv"):
        if _text(row.get("title")) not in (None, "val"):
            continue
        if _text(row.get("series_id")) == series_id:
            game_id = _text(row.get("game_id"))
            if game_id is not None:
                game_ids.add(game_id)
    return Match(
        series_id=series_id,
        game_ids=tuple(sorted(game_ids)),
        completeness="partial" if game_ids else "unknown",
    )
