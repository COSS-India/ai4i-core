from fastapi import APIRouter

from app.routes import health, runs, threads

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(runs.router)
api_router.include_router(threads.router)

__all__ = ["api_router", "health"]
