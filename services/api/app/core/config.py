"""Validated application configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


class ConfigurationError(RuntimeError):
    """Raised when required external data configuration is unsafe or unavailable."""


@dataclass(frozen=True)
class AppConfig:
    """Runtime settings loaded from the process environment."""

    stl_data_dir: Path


def get_config() -> AppConfig:
    """Load the external GRID data root without substituting a local fallback."""

    configured = os.environ.get("STL_DATA_DIR")
    if configured is None or not configured.strip():
        raise ConfigurationError("STL_DATA_DIR is required")
    try:
        data_root = Path(configured).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as error:
        raise ConfigurationError("STL_DATA_DIR does not resolve to an existing directory") from error
    if not data_root.is_dir():
        raise ConfigurationError("STL_DATA_DIR must refer to a directory")

    repository_root = Path(__file__).resolve().parents[4]
    if data_root == repository_root or repository_root in data_root.parents:
        raise ConfigurationError("STL_DATA_DIR must be outside the repository")
    return AppConfig(stl_data_dir=data_root)
