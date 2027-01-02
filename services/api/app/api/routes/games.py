"""Read-only game, round, and timeline endpoints."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Query

from app.core.config import ConfigurationError, get_config
from app.domain.models import GameDetail, Round, TimelinePage
from app.ingestion.ability_reader import AbilityReadError
from app.ingestion.catalog import CatalogError
from app.ingestion.grid_reader import FeedReadError
from app.reconstruction.pipeline import reconstruct_from_data_root
from app.reconstruction.result_builder import game_detail
from app.reconstruction.timeline_builder import (
    TimelineError,
    build_timeline_page,
)


router = APIRouter(prefix="/matches", tags=["games"])
TimelineKind = Literal[
    "event",
    "kill",
    "damage",
    "spike",
    "position",
    "ability_cast",
    "game_lifecycle",
    "round_lifecycle",
]


@router.get("/{series_id}/games/{game_id}", response_model=GameDetail)
def get_game(series_id: str, game_id: str) -> GameDetail:
    """Return a game projection with opaque player references and no raw state."""

    return game_detail(_reconstruct(series_id, game_id))


@router.get(
    "/{series_id}/games/{game_id}/rounds/{round_id}",
    response_model=Round,
)
def get_round(series_id: str, game_id: str, round_id: str) -> Round:
    """Return one explicitly reconstructed round."""

    result = _reconstruct(series_id, game_id)
    matches = tuple(item for item in result.rounds if item.round_id == round_id)
    if not matches:
        raise HTTPException(status_code=404, detail="Round not found.")
    if len(matches) > 1:
        raise HTTPException(
            status_code=409,
            detail="Round identity is ambiguous across feed sessions.",
        )
    return matches[0]


@router.get(
    "/{series_id}/games/{game_id}/timeline",
    response_model=TimelinePage,
)
def get_timeline(
    series_id: str,
    game_id: str,
    round_id: str | None = None,
    kind: TimelineKind | None = None,
    session_id: str | None = None,
    cursor: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
) -> TimelinePage:
    """Return a bounded page in one confirmed session timeline."""

    result = _reconstruct(series_id, game_id)
    try:
        return build_timeline_page(
            result.events,
            result.positions,
            result.ability_casts,
            game_id=game_id,
            round_id=round_id,
            kind=kind,
            session_id=session_id,
            available_sessions=result.session_keys,
            cursor=cursor,
            limit=limit,
        ).page
    except TimelineError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


def _reconstruct(series_id: str, game_id: str):
    try:
        config = get_config()
        return reconstruct_from_data_root(
            config.stl_data_dir,
            series_id,
            game_id,
        )
    except ConfigurationError as error:
        raise HTTPException(
            status_code=503,
            detail="External GRID data configuration is unavailable.",
        ) from error
    except CatalogError as error:
        status = 404 if "not found" in str(error) else 503
        detail = "Series or game not found." if status == 404 else "Catalog metadata is unavailable."
        raise HTTPException(status_code=status, detail=detail) from error
    except (FeedReadError, AbilityReadError) as error:
        raise HTTPException(
            status_code=503,
            detail="The selected source feed could not be processed safely.",
        ) from error
