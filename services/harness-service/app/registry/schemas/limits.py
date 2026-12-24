"""GET /api/v1/agents/limits: the registry limits callers can hit."""

from typing import Dict

from pydantic import BaseModel

from app.registry.schemas.common import SuccessResponse


class Range(BaseModel):
    min: int
    max: int
    default: int


class FloatRange(BaseModel):
    min: float
    max: float


class AgentLimitsData(BaseModel):
    instructions_max_bytes: int
    temperature: FloatRange
    # Per spec limit (max_steps, max_tool_calls, ...): its minimum, the platform
    # maximum publish enforces, and the value used when the spec leaves it out.
    spec_limits: Dict[str, Range]
    max_tools: int
    max_skills: int


class ToolLimitsData(BaseModel):
    server_max_tools: int
    description_max_bytes: int
    openapi_doc_max_bytes: int
    python_code_max_bytes: int
    test_arguments_max_bytes: int
    timeout_ms: Range
    max_output_bytes: Range


class SkillLimitsData(BaseModel):
    file_max_bytes: int
    content_max_bytes: int
    description_max_chars: int


class RegistryLimitsData(BaseModel):
    agent: AgentLimitsData
    tool: ToolLimitsData
    skill: SkillLimitsData
    review_comment_max_chars: int
    request_max_bytes: int


class RegistryLimitsResponse(SuccessResponse):
    data: RegistryLimitsData
