"""Traceable state and reconstruction provenance models."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from .event import SourceRef, StrictModel


class Provenance(StrictModel):
    """Evidence and scope responsible for a reconstructed value or status."""

    field_path: str
    scope: Literal["series", "game", "round", "player", "team", "event", "position"]
    source: SourceRef
    status: Literal["known", "partial", "unknown", "conflicted", "stale"] = "known"
    message: str | None = None


class ProvenancedValue(StrictModel):
    """A reconstructed value that distinguishes known, null, unknown, and conflict."""

    status: Literal["known", "unknown", "conflicted", "stale"] = "unknown"
    value: Any | None = None
    provenance: tuple[Provenance, ...] = Field(default_factory=tuple)

    def is_explicit_null(self) -> bool:
        """Return true only for a known value whose serialized value is null."""

        return self.status == "known" and self.value is None


class ReconstructionDiagnostic(StrictModel):
    """Structured, payload-free diagnostic for an integrity or scope issue."""

    code: str
    severity: Literal["info", "warning", "error"] = "warning"
    scope: Literal["series", "session", "game", "round", "player", "position", "timeline"] = "series"
    scope_id: str | None = None
    source_event_ids: tuple[str, ...] = ()
    message: str
