"""What the model is sent: system prompt, skills block, tool functions, request payload."""

from langchain_core.messages import AnyMessage

from app.agent.guards import GuardState
from app.agent.messages import to_openai
from app.clients import ResolvedSkill, ResolvedTool

# Built-in function the harness gives an agent that has skills; it never goes
# through the tool gateway.
LOAD_SKILL = "load_skill"


def tools_payload(tools: list[ResolvedTool]) -> list[dict]:
    return [
        {
            "type": "function",
            "function": {"name": t.exposed_name, "description": t.description, "parameters": t.input_schema},
        }
        for t in tools
    ]


def skills_block(skills: list[ResolvedSkill]) -> str:
    """One line per skill (name and description only), and when to load one."""
    lines = "\n".join(f"- {s.name}: {' '.join(s.description.split())}" for s in skills)
    return (
        f"<available_skills>\n{lines}\n</available_skills>\n"
        f"When a task matches one of these skills, call {LOAD_SKILL}(name) to load its "
        "instructions before answering."
    )


def system_prompt(instructions: str, skills: list[ResolvedSkill]) -> str:
    if not skills:
        return instructions
    return f"{instructions}\n\n{skills_block(skills)}" if instructions else skills_block(skills)


def load_skill_function(skills: list[ResolvedSkill]) -> dict:
    return {
        "type": "function",
        "function": {
            "name": LOAD_SKILL,
            "description": "Load the full instructions of one of the available skills.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string", "enum": [s.name for s in skills]}},
                "required": ["name"],
                "additionalProperties": False,
            },
        },
    }


def build_llm_payload(state: GuardState, messages: list[AnyMessage]) -> dict:
    agent = state.agent
    llm = agent.spec.get("llm") or {}
    remaining_output = state.limits["max_output_tokens"] - state.totals.output_tokens
    max_tokens = min(int(llm["max_tokens"]), remaining_output) if llm.get("max_tokens") else remaining_output
    payload: dict = {
        "model": agent.model_service_id,
        "messages": to_openai(messages, system_prompt(agent.spec.get("instructions") or "", agent.skills)),
        "max_tokens": max_tokens,
        "stream": False,
    }
    if llm.get("temperature") is not None:
        payload["temperature"] = llm["temperature"]
    tools = tools_payload(agent.tools)
    if agent.skills:
        tools.append(load_skill_function(agent.skills))
    if tools:
        payload["tools"] = tools
        if agent.supports_parallel_tool_calls:
            payload["parallel_tool_calls"] = bool(llm.get("parallel_tool_calls", False))
    return payload
