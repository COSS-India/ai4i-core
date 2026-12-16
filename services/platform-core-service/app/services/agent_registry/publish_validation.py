"""Agent publish validation.

1. model_service_id exists and is published; its model has supports_tools.
2. Every bound tool version is published and its tool is active.
3. Every bound tool belongs to the agent's tenant or is platform-global.
4. exposed_name values are unique.
5. Every write-tool binding has approval_mode='never' set explicitly.
6. The spec validates against AgentSpec, limits are within platform maxima,
   and llm.parallel_tool_calls needs supports_parallel_tool_calls.

A bound tool version that is missing or belongs to another tenant is
reported the same way (TOOL_VERSION_NOT_FOUND), so publish never reveals
another tenant's rows.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import ValidationError as PydanticValidationError

from app.schemas.agent_registry.agent import PLATFORM_LIMIT_MAXIMA, AgentSpec


@dataclass(frozen=True)
class ModelServiceInfo:
    is_published: bool
    supports_tools: bool
    supports_parallel_tool_calls: bool


@dataclass(frozen=True)
class BoundTool:
    exposed_name: str
    tool_version_id: UUID
    approval_mode: Optional[str]
    # False when the tool version row doesn't exist.
    found: bool
    tool_tenant_id: Optional[int] = None
    version_status: Optional[str] = None
    tool_status: Optional[str] = None
    side_effect: Optional[str] = None


@dataclass(frozen=True)
class Problem:
    code: str
    message: str
    # Where in the version the problem is: "model_service_id", "spec.<path>",
    # "bindings.<exposed_name>", "bindings"; None when it isn't one place.
    field: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"code": self.code, "message": self.message}
        if self.field is not None:
            out["field"] = self.field
        return out


def _binding_field(exposed_name: str) -> str:
    return f"bindings.{exposed_name}"


def _service_problems(model_service_id: str, service: Optional[ModelServiceInfo]) -> List[Problem]:
    if service is None:
        return [Problem("MODEL_SERVICE_NOT_FOUND", f"Model service '{model_service_id}' not found.", "model_service_id")]
    if not service.is_published:
        return [
            Problem(
                "MODEL_SERVICE_NOT_PUBLISHED",
                f"Model service '{model_service_id}' is not published.",
                "model_service_id",
            )
        ]
    if not service.supports_tools:
        return [
            Problem(
                "MODEL_NOT_TOOL_CAPABLE",
                f"The model behind '{model_service_id}' does not support tools.",
                "model_service_id",
            )
        ]
    return []


def _binding_problems(b: BoundTool, agent_tenant_id: int) -> List[Problem]:
    field = _binding_field(b.exposed_name)
    if not b.found or (b.tool_tenant_id is not None and b.tool_tenant_id != agent_tenant_id):
        return [
            Problem(
                "TOOL_VERSION_NOT_FOUND",
                f"Tool version {b.tool_version_id} ('{b.exposed_name}') not found.",
                field,
            )
        ]
    problems: List[Problem] = []
    if b.version_status != "published":
        problems.append(
            Problem(
                "TOOL_VERSION_NOT_PUBLISHED",
                f"Tool version bound as '{b.exposed_name}' is {b.version_status}, not published.",
                field,
            )
        )
    if b.tool_status == "blocked":
        problems.append(Problem("TOOL_BLOCKED", f"Tool bound as '{b.exposed_name}' is blocked.", field))
    elif b.tool_status != "active":
        problems.append(
            Problem("TOOL_NOT_ACTIVE", f"Tool bound as '{b.exposed_name}' is {b.tool_status}.", field)
        )
    # 5. write tools need an explicit approval_mode='never'
    if b.side_effect == "write" and b.approval_mode != "never":
        problems.append(
            Problem(
                "WRITE_TOOL_APPROVAL_REQUIRED",
                f"'{b.exposed_name}' is a write tool; its binding must set approval_mode 'never'.",
                field,
            )
        )
    return problems


def _schema_problem(err: Any) -> Problem:
    path = ".".join(str(part) for part in err["loc"])
    return Problem("INVALID_AGENT_SPEC", err["msg"], f"spec.{path}" if path else "spec")


def _spec_problems(
    spec: Dict[str, Any], model_service_id: str, service: Optional[ModelServiceInfo]
) -> List[Problem]:
    try:
        parsed = AgentSpec.model_validate(spec)
    except PydanticValidationError as exc:
        return [_schema_problem(err) for err in exc.errors(include_url=False)]
    problems: List[Problem] = []
    limits = parsed.limits.model_dump()
    for key, maximum in PLATFORM_LIMIT_MAXIMA.items():
        if limits[key] > maximum:
            problems.append(
                Problem(
                    "LIMIT_ABOVE_PLATFORM_MAX",
                    f"limits.{key}={limits[key]} exceeds the platform maximum {maximum}.",
                    f"spec.limits.{key}",
                )
            )
    if parsed.llm.parallel_tool_calls and service is not None and not service.supports_parallel_tool_calls:
        problems.append(
            Problem(
                "MODEL_NOT_PARALLEL_TOOL_CAPABLE",
                f"llm.parallel_tool_calls is true but the model behind '{model_service_id}' "
                "does not support parallel tool calls.",
                "spec.llm.parallel_tool_calls",
            )
        )
    return problems


def validate_agent_publish(
    *,
    agent_tenant_id: int,
    model_service_id: str,
    service: Optional[ModelServiceInfo],
    spec: Dict[str, Any],
    bindings: List[BoundTool],
) -> List[Problem]:
    # 1. model service
    problems = _service_problems(model_service_id, service)

    # 2 + 3 + 5. bound tool versions
    for b in bindings:
        problems.extend(_binding_problems(b, agent_tenant_id))

    # 4. exposed_name uniqueness
    names = [b.exposed_name for b in bindings]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        problems.append(
            Problem("DUPLICATE_EXPOSED_NAME", f"exposed_name duplicated: {', '.join(dupes)}.", "bindings")
        )

    # 6. spec: one problem per schema error
    problems.extend(_spec_problems(spec, model_service_id, service))
    return problems
