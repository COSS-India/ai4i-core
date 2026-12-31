"""Agent run-token schemas (internal, harness-service → auth-service)."""

from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.constants import RUN_TOKEN_MAX_TTL_SECONDS


class RunTokenRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "tenant_id": 1,
                    "user_id": None,
                    "application_id": 7,
                    "api_key_id": 12,
                    "tier_id": None,
                    "agent_id": "6f1c1a52-2b8e-4f1e-9a57-0d1b5d1f2c11",
                    "agent_name": "usage-helper",
                    "agent_version_id": "0b9f0e2a-7a43-4d6b-9a3c-5c0f9e8d7b21",
                    "run_id": "f3a2c1d0-1b2c-4d5e-8f90-a1b2c3d4e5f6",
                    "run_created_at": "2026-12-12T10:00:00Z",
                    "ttl_seconds": 360,
                }
            ]
        }
    )

    tenant_id: int
    user_id: Optional[UUID] = None
    application_id: Optional[int] = None
    api_key_id: Optional[int] = None
    tier_id: Optional[str] = None
    agent_id: UUID
    # Same rule as agent names in the registry; sent upstream as X-Agent-Name.
    agent_name: str = Field(..., pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
    agent_version_id: UUID
    run_id: UUID
    run_created_at: datetime = Field(
        ..., description="When the run was accepted. A user's logout at or after it ends the run, re-mints included."
    )
    ttl_seconds: int = Field(
        ...,
        gt=0,
        le=RUN_TOKEN_MAX_TTL_SECONDS,
        description=f"Token lifetime, at most {RUN_TOKEN_MAX_TTL_SECONDS} s.",
    )

    @model_validator(mode="after")
    def has_principal(self) -> "RunTokenRequest":
        # A token with neither would skip the logout check and never be billed.
        if self.user_id is None and self.api_key_id is None:
            raise ValueError("user_id or api_key_id is required")
        return self


class RunTokenResponse(BaseModel):
    token: str
    expires_at: datetime
