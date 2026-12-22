"""Agent publish validation (run by the approving review).

1. model_service_id exists and is published; its model has supports_tools.
2. Every bound tool is published and its server active.
3. Every bound tool belongs to the agent's tenant, is platform-global, or is
   another tenant's tool on a public server. A public agent binds no tool that
   takes an API key on a private server: other tenants can't set a key for it.
4. exposed_name values are unique.
5. The spec validates against AgentSpec, limits are within platform maxima,
   and llm.parallel_tool_calls needs supports_parallel_tool_calls.
6. Every bound skill version is published and its skill active, and belongs
   to the agent's tenant, is global or is another tenant's public skill; skill names are unique, there are at
   most ``max_skills`` of them, and no tool is exposed as ``load_skill``
   (the name the harness gives the skill loader).

A bound tool that is missing or belongs to another tenant and isn't shared
is reported the same way (TOOL_NOT_FOUND), so publish never reveals another
tenant's private rows.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence
from uuid import UUID

from pydantic import ValidationError as PydanticValidationError

from app.registry.repositories.agent_repository import ModelServiceInfo
from app.registry.schemas.agent import PLATFORM_LIMIT_MAXIMA, AgentSpec


@dataclass(frozen=True)
class BoundTool:
    """A tool binding as publish sees it: the version it will be pinned to."""

    exposed_name: str
    tool_id: UUID
    # False when the tool row doesn't exist.
    found: bool
    tool_tenant_id: Optional[int] = None
    version: Optional[int] = None
    version_status: Optional[str] = None
    server_status: Optional[str] = None
    server_public: bool = False
    # Takes an API key on a tenant's private server (resolve.key_not_shareable).
    key_not_shareable: bool = False
    # The server no longer lists the tool.
    tool_removed: bool = False


@dataclass(frozen=True)
class BoundSkill:
    """A skill binding as publish sees it: the version it will be pinned to."""

    name: str
    skill_id: UUID
    skill_version_id: UUID
    version: int
    skill_tenant_id: Optional[int]
    skill_status: str
    version_status: str
    skill_public: bool = False


# Exposed name of the harness's built-in skill loader tool.
LOAD_SKILL_TOOL_NAME = "load_skill"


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


def _binding_problems(b: BoundTool, agent_tenant_id: int, agent_public: bool) -> List[Problem]:
    field = _binding_field(b.exposed_name)
    foreign = b.tool_tenant_id is not None and b.tool_tenant_id != agent_tenant_id
    if not b.found or (foreign and not b.server_public):
        return [Problem("TOOL_NOT_FOUND", f"Tool {b.tool_id} ('{b.exposed_name}') not found.", field)]
    problems: List[Problem] = []
    if b.tool_removed:
        problems.append(
            Problem(
                "TOOL_NOT_PUBLISHED",
                f"Tool bound as '{b.exposed_name}' is no longer on its server.",
                field,
            )
        )
    elif b.version_status != "published":
        problems.append(
            Problem(
                "TOOL_NOT_PUBLISHED",
                f"Tool bound as '{b.exposed_name}' version {b.version} is {b.version_status}, not published.",
                field,
            )
        )
    if agent_public and b.key_not_shareable:
        problems.append(
            Problem(
                "TOOL_KEY_NOT_SHAREABLE",
                f"'{b.exposed_name}' needs an API key and its server is private, so other institutions running "
                "this shared agent can't set theirs. Share the server, or keep the agent private.",
                field,
            )
        )
    if b.server_status != "active":
        problems.append(
            Problem(
                "TOOL_SERVER_NOT_ACTIVE",
                f"The server of the tool bound as '{b.exposed_name}' is {b.server_status}.",
                field,
            )
        )
    return problems


def _skill_problems(sk: BoundSkill, agent_tenant_id: int) -> List[Problem]:
    field = f"skills.{sk.name}"
    if sk.skill_tenant_id is not None and sk.skill_tenant_id != agent_tenant_id and not sk.skill_public:
        return [Problem("SKILL_VERSION_NOT_FOUND", f"Skill '{sk.name}' not found.", field)]
    problems: List[Problem] = []
    if sk.version_status != "published":
        problems.append(
            Problem(
                "SKILL_VERSION_NOT_PUBLISHED",
                f"Skill '{sk.name}' version {sk.version} is {sk.version_status}, not published.",
                field,
            )
        )
    if sk.skill_status != "active":
        problems.append(Problem("SKILL_NOT_ACTIVE", f"Skill '{sk.name}' is {sk.skill_status}.", field))
    return problems


def _skill_set_problems(
    skills: Sequence[BoundSkill], max_skills: Optional[int], exposed_names: List[str]
) -> List[Problem]:
    """Problems of the skills taken together: names, count, and the loader's reserved name."""
    problems: List[Problem] = []
    skill_names = [sk.name for sk in skills]
    skill_dupes = sorted({n for n in skill_names if skill_names.count(n) > 1})
    if skill_dupes:
        problems.append(
            Problem("DUPLICATE_SKILL_NAME", f"Skill name duplicated: {', '.join(skill_dupes)}.", "skills")
        )
    if max_skills is not None and len(skills) > max_skills:
        problems.append(
            Problem("TOO_MANY_SKILLS", f"{len(skills)} skills bound; at most {max_skills} are allowed.", "skills")
        )
    if skills and LOAD_SKILL_TOOL_NAME in exposed_names:
        problems.append(
            Problem(
                "RESERVED_TOOL_NAME",
                f"'{LOAD_SKILL_TOOL_NAME}' is reserved for loading skills; expose the tool under another name.",
                _binding_field(LOAD_SKILL_TOOL_NAME),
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
    skills: Sequence[BoundSkill] = (),
    max_skills: Optional[int] = None,
    agent_public: bool = False,
) -> List[Problem]:
    # 1. model service
    problems = _service_problems(model_service_id, service)

    # 2 + 3. bound tools
    for b in bindings:
        problems.extend(_binding_problems(b, agent_tenant_id, agent_public))

    # 4. exposed_name uniqueness
    names = [b.exposed_name for b in bindings]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        problems.append(
            Problem("DUPLICATE_EXPOSED_NAME", f"exposed_name duplicated: {', '.join(dupes)}.", "bindings")
        )

    # 6. skills
    for sk in skills:
        problems.extend(_skill_problems(sk, agent_tenant_id))
    problems.extend(_skill_set_problems(skills, max_skills, names))

    # 5. spec: one problem per schema error
    problems.extend(_spec_problems(spec, model_service_id, service))
    return problems
