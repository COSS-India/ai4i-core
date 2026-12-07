"""Same tools, same loop - but run through the openai-agents SDK's Agent +
Runner instead of the hand-rolled loop in app/agent.py. Point of comparison:
nothing here reimplements get_tenant_details/get_application_details, it just
wraps them with @function_tool, which derives each tool's name/description/
parameters schema from the function signature and docstring instead of the
hand-written TOOL_SCHEMAS in app/tools.py.

set_tracing_disabled is required: by default the SDK tries to upload run
traces to OpenAI's platform, which fails since we're pointed at an internal
OpenAI-compatible endpoint instead of a real OpenAI account.
"""
from agents import Agent, OpenAIChatCompletionsModel, Runner, function_tool, set_tracing_disabled
from openai import AsyncOpenAI

from app.config import settings
from app.context import forwarded_headers
from app.tools import get_application_details, get_tenant_details

set_tracing_disabled(True)

_client = AsyncOpenAI(base_url=settings.llm_base_url, api_key=settings.llm_api_key or "unused")
_model = OpenAIChatCompletionsModel(model=settings.llm_model, openai_client=_client)

DEFAULT_SDK_AGENT = Agent(
    name="tool-call-agent-sdk",
    instructions="Answer questions about tenants and applications using the available tools.",
    model=_model,
    tools=[function_tool(get_tenant_details), function_tool(get_application_details)],
)


async def run(agent: Agent, user_message: str, headers: dict[str, str]) -> str:
    """Answer one user message with `agent`, calling its tools as the LLM asks for them."""
    token = forwarded_headers.set(headers)
    try:
        result = await Runner.run(agent, user_message, max_turns=settings.max_tool_turns)
        return result.final_output or ""
    finally:
        forwarded_headers.reset(token)
