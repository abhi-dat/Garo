"""FastAPI application entry point."""

from fastapi import FastAPI

from app.api.routes.games import router as games_router
from app.api.routes.health import router as health_router
from app.api.routes.matches import router as matches_router

app = FastAPI(title="Decision Review API")
app.include_router(health_router)
app.include_router(matches_router)
app.include_router(games_router)
