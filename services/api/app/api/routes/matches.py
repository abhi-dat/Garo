"""Read-only series metadata endpoint."""

from fastapi import APIRouter, HTTPException

from app.core.config import ConfigurationError, get_config
from app.domain.models import Match
from app.ingestion.catalog import CatalogError, resolve_match


router = APIRouter(prefix="/matches", tags=["matches"])


@router.get("/{series_id}", response_model=Match)
def get_match(series_id: str) -> Match:
    """Return catalog metadata for one series without exposing local paths."""

    try:
        config = get_config()
        return resolve_match(config.stl_data_dir, series_id)
    except ConfigurationError as error:
        raise HTTPException(
            status_code=503,
            detail="External GRID data configuration is unavailable.",
        ) from error
    except CatalogError as error:
        status = 404 if "not found" in str(error) else 503
        detail = "Series not found." if status == 404 else "Series metadata is unavailable."
        raise HTTPException(status_code=status, detail=detail) from error
