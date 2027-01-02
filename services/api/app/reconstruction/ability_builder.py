"""Identity-checked joins from streamed ability records to GRID events."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from app.domain.models import AbilityCast, NormalizedEvent, ReconstructionDiagnostic
from app.ingestion.ability_reader import (
    AbilityReaderDiagnostic,
    AbilitySupplementRecord,
)

from .identity import player_ref_for


@dataclass(frozen=True)
class AbilityProjection:
    casts: tuple[AbilityCast, ...]
    diagnostics: tuple[ReconstructionDiagnostic, ...]


def project_ability_casts(
    records: Iterable[AbilitySupplementRecord | AbilityReaderDiagnostic],
    events: Iterable[NormalizedEvent],
) -> AbilityProjection:
    """Join only unique in-grid ability events with consistent source identities."""

    by_id: dict[str, list[NormalizedEvent]] = {}
    for event in events:
        if event.event_type == "player-used-ability":
            by_id.setdefault(event.event_id, []).append(event)

    casts: list[AbilityCast] = []
    diagnostics: list[ReconstructionDiagnostic] = []
    for record in records:
        if isinstance(record, AbilityReaderDiagnostic):
            diagnostics.append(
                ReconstructionDiagnostic(
                    code=record.code,
                    severity="warning",
                    scope="series",
                    scope_id=None,
                    message=record.message,
                )
            )
            continue

        match: NormalizedEvent | None = None
        join_status = "unknown"
        join_diagnostic: str | None = None
        candidates = by_id.get(record.grid_event_id or "", ())
        if record.in_grid is False:
            join_status = "not_in_grid"
        elif record.in_grid is None:
            join_status = "unknown"
            join_diagnostic = "Supplement in_grid flag is unavailable."
        elif record.grid_event_id is None:
            join_status = "unmatched"
            join_diagnostic = "Supplement record has no grid_event_id."
        elif not candidates:
            join_status = "unmatched"
            join_diagnostic = "No supported player-used-ability event matches this source ID."
        elif len(candidates) != 1:
            join_status = "ambiguous"
            join_diagnostic = "More than one supported event matches this source ID."
        else:
            candidate = candidates[0]
            if candidate.session_status != "confirmed":
                join_status = "ambiguous"
                join_diagnostic = "Matching event has unknown or ambiguous session attribution."
            elif record.series_id != candidate.series_id:
                join_status = "unmatched"
                join_diagnostic = "Supplement and GRID event series identities differ."
            elif record.game_id is None or record.game_id != candidate.game_id:
                join_status = "unmatched"
                join_diagnostic = "Supplement and GRID event game identities are not equal."
            elif (
                record.player_id is None
                or candidate.actor is None
                or candidate.actor.entity_type != "player"
                or record.player_id != candidate.actor.source_id
            ):
                join_status = "unmatched"
                join_diagnostic = "Supplement and GRID event player identities are not equal."
            else:
                join_status = "joined"
                match = candidate

        player_ref = (
            player_ref_for(record.series_id, record.player_id)
            if record.series_id and record.player_id
            else None
        )
        position_status = record.position_status
        if record.in_grid is False and record.position_xyz is not None:
            position_status = "unusable"
        source_refs = (match.source,) if match is not None else ()
        diagnostics_for_cast = list(record.diagnostics)
        if join_diagnostic:
            diagnostics_for_cast.append(join_diagnostic)
            diagnostics.append(
                ReconstructionDiagnostic(
                    code="ability_join_" + join_status,
                    severity="warning",
                    scope="game" if record.game_id else "series",
                    scope_id=record.game_id or record.series_id,
                    source_event_ids=(record.grid_event_id,) if record.grid_event_id else (),
                    message=join_diagnostic,
                )
            )
        casts.append(
            AbilityCast(
                cast_event_id=record.grid_event_id,
                supplement_source_id=record.record_id,
                series_id=record.series_id,
                player_ref=player_ref,
                game_id=record.game_id,
                round_id=match.round_id if match is not None else None,
                ability=record.ability,
                slot=record.slot,
                session_key=match.session_key if match is not None else None,
                occurred_at=record.occurred_at,
                position_xyz=record.position_xyz,
                quality=record.quality,
                position_status=position_status,
                in_grid=record.in_grid,
                join_status=join_status,
                sources=source_refs,
                diagnostics=tuple(diagnostics_for_cast),
            )
        )

    return AbilityProjection(tuple(casts), tuple(diagnostics))
