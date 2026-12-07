from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    service_name: str = "tool-call-service"
    log_level: str = "INFO"
    host: str = "0.0.0.0"
    port: int = 8100

    # Any OpenAI-compatible /chat/completions endpoint. Point at AI Switch's
    # inference-service so the loop below runs through the platform, same as
    # agent-service. The model must support function/tool calling.
    llm_base_url: str = "http://inference-service:8000/api/v1"
    llm_api_key: str = ""
    llm_model: str = ""
    llm_temperature: float = 0.0

    # The real admin API the get_tenant_details tool calls.
    auth_service_url: str = "http://auth-service:8081"
    http_timeout_seconds: float = 30.0

    # Safety cap on LLM <-> tool round trips for one /chat call.
    max_tool_turns: int = 4


settings = Settings()
