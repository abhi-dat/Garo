"""Synchronous, read-only ingestion through game-scoped reconstruction."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from app.domain.models import FeedSession, ReconstructionDiagnostic
from app.ingestion.ability_reader import read_ability_records
from app.ingestion.catalog import CatalogResolution, resolve_catalog
from app.ingestion.grid_reader import (
    EnvelopeDiagnostic,
    EnvelopeRecord,
    read_envelopes,
)
from app.ingestion.ledger import DuplicateReversalLedger
from app.ingestion.normalizer import normalize_event
from app.ingestion.session_tracker import SessionContext, SessionTracker

from .result_builder import build_reconstruction_result


def reconstruct_from_data_root(
    data_root: Path,
    series_id: str,
    game_id: str,
):
    """Resolve and stream only the requested series feed and its declared supplement."""

    catalog = resolve_catalog(data_root, series_id, game_id)
    return reconstruct_catalog_selection(catalog)


def reconstruct_catalog_selection(catalog: CatalogResolution):
    """Run the transient event pipeline for one already-safe catalog selection."""

    tracker = SessionTracker(
        catalog.series_id,
        metadata_session_labels=catalog.metadata_session_labels,
    )
    ledger = DuplicateReversalLedger()
    diagnostics: list[ReconstructionDiagnostic] = []
    session_ended: set[str] = set()

    for item in read_envelopes(catalog.feed_path):
        if isinstance(item, EnvelopeDiagnostic):
            diagnostics.append(
                _diagnostic(item.code, item.message, item.line_number)
            )
            continue
        context = tracker.process(item)
        _collect_envelope_diagnostics(item, diagnostics)
        for event_index, raw_event in enumerate(item.events):
            outcome = normalize_event(
                item,
                raw_event,
                event_index,
                context,
                catalog.series_id,
            )
            for issue in outcome.diagnostics:
                diagnostics.append(
                    _diagnostic(issue.code, issue.message, issue.event_id)
                )
            if outcome.event is None:
                continue
            if "grid-ended-feed" == outcome.event.event_type and context.session_key:
                session_ended.add(context.session_key)
            submitted = ledger.submit(outcome.event)
            if submitted.diagnostic is not None:
                diagnostics.append(
                    _diagnostic(
                        submitted.diagnostic.code,
                        submitted.diagnostic.message,
                        outcome.event.event_id,
                    )
                )

    for issue in tracker.diagnostics:
        diagnostics.append(
            _diagnostic(issue.code, issue.message, issue.line_number)
        )

    sessions = tuple(
        FeedSession(
            series_id=catalog.series_id,
            session_key=session_key,
            ordinal=ordinal,
            metadata_session=(
                catalog.metadata_session_labels[ordinal - 1]
                if ordinal <= len(catalog.metadata_session_labels)
                else None
            ),
            status="confirmed",
            started=True,
            ended=session_key in session_ended,
            diagnostics=tuple(
                issue.code
                for issue in tracker.diagnostics
                if issue.line_number >= 0
            ),
        )
        for ordinal, session_key in sorted(tracker.confirmed_sessions.items())
    )

    ability_records: Iterable = ()
    if catalog.supplement_path is not None:
        ability_records = read_ability_records(catalog.supplement_path)

    map_name = catalog.map_names[0] if len(catalog.map_names) == 1 else None
    return build_reconstruction_result(
        catalog.series_id,
        catalog.game_id,
        tuple(ledger.first_events()),
        map_name=map_name,
        sessions=sessions,
        ability_records=ability_records,
        diagnostics=diagnostics,
    )


def _collect_envelope_diagnostics(
    envelope: EnvelopeRecord,
    diagnostics: list[ReconstructionDiagnostic],
) -> None:
    for item in envelope.diagnostics:
        diagnostics.append(
            _diagnostic(item.code, item.message, item.line_number)
        )


def _diagnostic(
    code: str,
    message: str,
    record: int | str,
) -> ReconstructionDiagnostic:
    return ReconstructionDiagnostic(
        code=code,
        severity="warning",
        scope="series",
        scope_id=str(record),
        message=message,
    )
