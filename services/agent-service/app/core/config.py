from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    service_name: str = "agent-service"
    log_level: str = "INFO"
    host: str = "0.0.0.0"
    port: int = 8099

    # LLM (OpenAI-compatible; AI Switch inference-service)
    llm_base_url: str = "http://inference-service:8000/api/v1"
    llm_api_key: str = ""
    llm_model: str = ""
    llm_temperature: float = 0.0
    llm_parallel_tool_calls: bool = True

    # Admin APIs
    platform_core_url: str = "http://platform-core-service:8095"
    auth_service_url: str = "http://auth-service:8081"
    tool_http_timeout_seconds: float = 30.0
    # true when the URLs above are a deployed gateway (APISIX on dev/staging):
    # it validates the token and injects identity itself, and rejects
    # client-sent X-* identity headers, so only Authorization is forwarded.
    downstream_via_gateway: bool = False

    # Agent loop
    agent_max_steps: int = 8

    # Python execution tool
    python_tool_enabled: bool = True
    python_tool_timeout_seconds: int = 10
    python_tool_memory_mb: int = 256
    python_tool_max_output_chars: int = 8000

    # Uploaded (dynamic) tools
    dynamic_tools_enabled: bool = True
    dynamic_tools_dir: str = "./data/tools"                # LangChain agent uploads
    openai_dynamic_tools_dir: str = "./data/openai_tools"  # OpenAI agent uploads


settings = Settings()
