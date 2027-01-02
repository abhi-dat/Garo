"""Stable opaque external references for internal GRID player identities."""

from __future__ import annotations

import hashlib


def player_ref_for(series_id: str, source_player_id: str) -> str:
    """Create a stable non-source player reference scoped to its series."""

    identity = f"{series_id}\0{source_player_id}".encode("utf-8")
    digest = hashlib.sha256(identity).hexdigest()[:24]
    return f"player_{digest}"
