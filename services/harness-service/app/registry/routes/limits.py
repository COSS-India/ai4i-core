"""GET /api/v1/tools/limits and GET /api/v1/agents/limits: the limits the
registry and runtime enforce, so clients check input against the platform's
values instead of copies of them. The same body on both paths: the tools and
skills pages read it with tools.read, the agents pages with agents.read.

Mounted before the tools and agents routers: /tools/{tool_id} and
/agents/{agent_id} would otherwise take the paths.
"""

from fastapi import APIRouter, Request

from app.core import limits
from app.core.config import settings
from app.registry.schemas.common import error_responses
from app.registry.schemas.limits import (
    AgentLimitsData,
    FloatRange,
    Range,
    RegistryLimitsData,
    RegistryLimitsResponse,
    SkillLimitsData,
    ToolLimitsData,
)
from app.registry.services.scope import caller_scope, require_read

router = APIRouter(tags=["Agent Registry"])


def registry_limits() -> RegistryLimitsData:
    return RegistryLimitsData(
        agent=AgentLimitsData(
            instructions_max_bytes=limits.INSTRUCTIONS_MAX_BYTES,
            temperature=FloatRange(min=limits.TEMPERATURE_MIN, max=limits.TEMPERATURE_MAX),
            spec_limits={
                key: Range(
                    min=limits.SPEC_LIMIT_MINIMA[key],
                    max=limits.SPEC_LIMIT_MAXIMA[key],
                    default=limits.SPEC_LIMIT_DEFAULTS[key],
                )
                for key in limits.SPEC_LIMIT_DEFAULTS
            },
            max_tools=settings.agent_max_tools,
            max_skills=settings.agent_max_skills,
        ),
        tool=ToolLimitsData(
            server_max_tools=limits.TOOL_SERVER_MAX_TOOLS,
            description_max_bytes=limits.DESCRIPTION_MAX_BYTES,
            openapi_doc_max_bytes=limits.OPENAPI_DOC_MAX_BYTES,
            python_code_max_bytes=limits.PYTHON_CODE_MAX_BYTES,
            test_arguments_max_bytes=limits.TEST_ARGUMENTS_MAX_BYTES,
            timeout_ms=Range(
                min=limits.TOOL_TIMEOUT_MS_MIN, max=limits.TOOL_TIMEOUT_MS_MAX, default=limits.TOOL_TIMEOUT_MS_DEFAULT
            ),
            max_output_bytes=Range(
                min=limits.TOOL_MAX_OUTPUT_BYTES_MIN,
                max=limits.TOOL_MAX_OUTPUT_BYTES_MAX,
                default=limits.TOOL_MAX_OUTPUT_BYTES_DEFAULT,
            ),
        ),
        skill=SkillLimitsData(
            file_max_bytes=limits.skill_file_max_bytes(settings.skill_content_max_bytes),
            content_max_bytes=settings.skill_content_max_bytes,
            description_max_chars=limits.SKILL_DESCRIPTION_MAX_CHARS,
        ),
        review_comment_max_chars=limits.REVIEW_COMMENT_MAX_CHARS,
        request_max_bytes=settings.max_request_bytes,
    )


@router.get("/tools/limits", responses=error_responses(403))
@router.get("/agents/limits", responses=error_responses(403))
async def get_registry_limits(request: Request) -> RegistryLimitsResponse:
    """The limits tool, agent and skill requests are checked against, with
    this environment's settings applied."""
    require_read(caller_scope(request))
    return RegistryLimitsResponse(success=True, data=registry_limits())
