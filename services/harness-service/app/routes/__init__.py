from fastapi import APIRouter

from app.a2a import routes as a2a
from app.registry.routes import agents, limits, skills, tools
from app.routes import health, runs, threads

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(runs.router)
api_router.include_router(threads.router)
api_router.include_router(a2a.router)
api_router.include_router(limits.router)  # before agents and tools: /agents/{agent_id}, /tools/{tool_id}
api_router.include_router(agents.router)
api_router.include_router(tools.router)
api_router.include_router(skills.router)

__all__ = ["api_router", "health"]
