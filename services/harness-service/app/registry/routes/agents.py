"""Agent registry endpoints (agentic framework).

Agents belong to the caller's tenant (X-Tenant-ID). Another tenant's agent
is 404, except that reads see its public agents (published and deprecated
versions, without the instructions). Reads need X-Tenant-ID or ADMIN; writes
need ADMIN or TENANT ADMIN of the owning tenant.

A version is edited while it is a draft (or review_failed). Its owner tests
it (every bound tool called once) and reviews it: approve publishes it,
reject needs a comment. A published version is then deprecated and finally
retired.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, Path, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from ai4i_core.bootstrap.database import get_db
from app.core.limits import VERSION_NUMBER_MAX
from app.registry.schemas.common import MessageMeta, error_responses
from app.registry.repositories.visibility import ListQuery
from app.registry.schemas.sharing import UpdateVisibilityResponse, VisibilityUpdate
from app.registry.schemas.tool import ReviewBody
from app.registry.schemas.agent import (
    AgentCreate,
    AgentTestBody,
    AgentVersionTestListData,
    AgentVersionTestResponse,
    ListAgentVersionTestResponse,
    AgentStatusUpdate,
    AgentVersionBody,
    AgentVersionCreate,
    AgentVersionResponse,
    CreateAgentResponse,
    GetAgentResponse,
    GetAgentVersionResponse,
    ListAgentResponse,
    UpdateAgentResponse,
)
from app.registry.services import agent_service
from app.registry.services.listing import list_params
from app.registry.services.scope import caller_scope

router = APIRouter(prefix="/agents", tags=["Agent Registry"])

_VERSION = Path(..., gt=0, le=VERSION_NUMBER_MAX)


@router.get("", responses=error_responses(403))
async def list_agents(
    request: Request, query: ListQuery = Depends(list_params), session: AsyncSession = Depends(get_db)
) -> ListAgentResponse:
    """Agents by name: the caller's tenant's and other tenants' public ones
    (``owner`` narrows it; ``every`` is every tenant's, for ADMIN). At most REGISTRY_LIST_LIMIT rows."""
    data = await agent_service.list_agents(session, caller_scope(request), query)
    return ListAgentResponse(success=True, data=data)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(403, 404, 409),
)
async def create_agent(
    payload: AgentCreate, request: Request, session: AsyncSession = Depends(get_db)
) -> CreateAgentResponse:
    """Create an agent and its version 1 as a draft. 404 if a bound tool
    isn't visible to the tenant, 409 if the name is taken."""
    data = await agent_service.create_agent(session, caller_scope(request), payload)
    return CreateAgentResponse(
        success=True, data=data, meta=MessageMeta(message=f"Agent '{data.agent.name}' created.")
    )


@router.get("/{agent_id}", responses=error_responses(403, 404))
async def get_agent(agent_id: UUID, request: Request, session: AsyncSession = Depends(get_db)) -> GetAgentResponse:
    data = await agent_service.get_agent(session, caller_scope(request), agent_id)
    return GetAgentResponse(success=True, data=data)


@router.patch("/{agent_id}", responses=error_responses(403, 404, 409))
async def update_agent(
    agent_id: UUID, payload: AgentStatusUpdate, request: Request, session: AsyncSession = Depends(get_db)
) -> UpdateAgentResponse:
    """Change the agent's status. ``suspended`` rejects new runs;
    ``retired`` is final."""
    item = await agent_service.update_agent_status(
        session, caller_scope(request), agent_id, payload, request.app.state.http_client
    )
    return UpdateAgentResponse(
        success=True, data=item, meta=MessageMeta(message=f"Agent '{item.name}' is {item.status}.")
    )


@router.post(
    "/{agent_id}/versions",
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(403, 404, 409),
)
async def create_agent_version(
    agent_id: UUID, payload: AgentVersionCreate, request: Request, session: AsyncSession = Depends(get_db)
) -> AgentVersionResponse:
    """New draft version copied from ``from_version``."""
    item = await agent_service.create_agent_version(session, caller_scope(request), agent_id, payload)
    return AgentVersionResponse(
        success=True, data=item, meta=MessageMeta(message=f"Agent version {item.version} created.")
    )


@router.get(
    "/{agent_id}/versions/{version}", responses=error_responses(403, 404)
)
async def get_agent_version(
    agent_id: UUID, request: Request, version: int = _VERSION, session: AsyncSession = Depends(get_db)
) -> GetAgentVersionResponse:
    item = await agent_service.get_agent_version(session, caller_scope(request), agent_id, version)
    return GetAgentVersionResponse(success=True, data=item)


@router.put(
    "/{agent_id}/versions/{version}",
    responses=error_responses(403, 404, 409),
)
async def update_agent_version(
    agent_id: UUID,
    payload: AgentVersionBody,
    request: Request,
    version: int = _VERSION,
    session: AsyncSession = Depends(get_db),
) -> AgentVersionResponse:
    """Replace a draft version's model service, spec, tools and skills. A
    review_failed version becomes a draft again; 409 for any other status."""
    item = await agent_service.update_agent_version(session, caller_scope(request), agent_id, version, payload)
    return AgentVersionResponse(
        success=True, data=item, meta=MessageMeta(message=f"Agent version {version} updated.")
    )


@router.post(
    "/{agent_id}/versions/{version}/tests",
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(403, 404, 409),
)
async def test_agent_version(
    agent_id: UUID,
    payload: AgentTestBody,
    request: Request,
    version: int = _VERSION,
    session: AsyncSession = Depends(get_db),
) -> AgentVersionTestResponse:
    """Call every bound tool once and store the results; the test fails when
    any tool does. A tool not named in ``arguments`` is called with the
    arguments of its newest passing review test."""
    item = await agent_service.test_agent_version(
        session, caller_scope(request), agent_id, version, payload, request.app.state.gateway.executor
    )
    return AgentVersionTestResponse(
        success=True, data=item, meta=MessageMeta(message="Test passed." if item.passed else "Test failed.")
    )


@router.get("/{agent_id}/versions/{version}/tests", responses=error_responses(403, 404))
async def list_agent_version_tests(
    agent_id: UUID, request: Request, version: int = _VERSION, session: AsyncSession = Depends(get_db)
) -> ListAgentVersionTestResponse:
    """The version's newest tests, newest first."""
    items = await agent_service.list_agent_version_tests(session, caller_scope(request), agent_id, version)
    return ListAgentVersionTestResponse(success=True, data=AgentVersionTestListData(items=items))


@router.post("/{agent_id}/versions/{version}/review", responses=error_responses(403, 404, 409))
async def review_agent_version(
    agent_id: UUID,
    payload: ReviewBody,
    request: Request,
    version: int = _VERSION,
    session: AsyncSession = Depends(get_db),
) -> AgentVersionResponse:
    """``approve`` publishes a draft or failed version: its newest test, of
    the version as it is now, must have passed (409 TEST_REQUIRED,
    TEST_FAILED), the model service must be published and tool-capable,
    every bound tool published, and the spec within platform limits (422
    lists every failure). ``reject`` sets review_failed and needs a comment."""
    item = await agent_service.review_agent_version(session, caller_scope(request), agent_id, version, payload)
    return AgentVersionResponse(
        success=True, data=item, meta=MessageMeta(message=f"Agent version {version} is {item.status}.")
    )


@router.post(
    "/{agent_id}/versions/{version}/deprecate",
    responses=error_responses(403, 404, 409),
)
async def deprecate_agent_version(
    agent_id: UUID, request: Request, version: int = _VERSION, session: AsyncSession = Depends(get_db)
) -> AgentVersionResponse:
    """published → deprecated. A run that names this version still starts;
    a run without a version uses the highest published one. 409 for any
    other status."""
    item = await agent_service.step_agent_version_status(
        session, caller_scope(request), agent_id, version, "deprecated"
    )
    return AgentVersionResponse(
        success=True, data=item, meta=MessageMeta(message=f"Agent version {version} deprecated.")
    )


@router.post(
    "/{agent_id}/versions/{version}/retire",
    responses=error_responses(403, 404, 409),
)
async def retire_agent_version(
    agent_id: UUID, request: Request, version: int = _VERSION, session: AsyncSession = Depends(get_db)
) -> AgentVersionResponse:
    """deprecated → retired. A retired version can't be run. 409 for any
    other status."""
    item = await agent_service.step_agent_version_status(session, caller_scope(request), agent_id, version, "retired")
    return AgentVersionResponse(
        success=True, data=item, meta=MessageMeta(message=f"Agent version {version} retired.")
    )


@router.patch("/{agent_id}/visibility", responses=error_responses(403, 404, 409))
async def update_agent_visibility(
    agent_id: UUID, payload: VisibilityUpdate, request: Request, session: AsyncSession = Depends(get_db)
) -> UpdateVisibilityResponse:
    """``public`` lets every tenant find and run the agent once a version is
    published; their runs use their own API keys for its tools. Back to
    ``private`` needs ``confirm: true`` (409 CONFIRMATION_REQUIRED first)."""
    data = await agent_service.set_agent_visibility(session, caller_scope(request), agent_id, payload)
    return UpdateVisibilityResponse(
        success=True, data=data, meta=MessageMeta(message=f"Agent is {data.visibility}.")
    )
