"""Run-token validation through auth-service forward-auth (impl-contract.md §3.1)."""

import logging
from dataclasses import dataclass
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

TOOL_CALLS_PATH = "/internal/v1/tool-calls"


@dataclass(frozen=True)
class RunIdentity:
    tenant_id: int
    agent_id: str
    agent_version_id: str
    run_id: str
    # From the run's originating request; absent when it had none (e.g. a JWT caller).
    application_id: Optional[int] = None
    api_key_id: Optional[int] = None
    tier_id: Optional[str] = None
    user_id: Optional[str] = None


def _positive_int(value: Optional[str]) -> Optional[int]:
    value = (value or "").strip()
    return int(value) if value.isdigit() and int(value) > 0 else None


class AuthRejected(Exception):
    """auth-service refused the token; status/body are passed through to the caller."""

    def __init__(self, status_code: int, body: bytes, media_type: Optional[str]):
        super().__init__(status_code)
        self.status_code = status_code
        self.body = body
        self.media_type = media_type


class AuthUnavailable(Exception):
    pass


class RunTokenValidator:
    """Validates on every call, uncached: auth-service checks the run and agent
    revoke markers and the originating key's budget and quota each time, so a
    cancelled run, a suspended agent or an exhausted budget stops the very next
    tool call."""

    def __init__(self, client: httpx.AsyncClient, auth_service_url: str):
        self._client = client
        self._url = auth_service_url.rstrip("/") + "/api/v1/auth/validate"

    async def validate(self, token: str) -> RunIdentity:
        try:
            response = await self._client.get(
                self._url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Original-Method": "POST",
                    "X-Original-URI": TOOL_CALLS_PATH,
                },
            )
        except httpx.HTTPError as exc:
            logger.warning("auth-service validate failed: %s", type(exc).__name__)
            raise AuthUnavailable() from exc
        # 429: the originating key's budget or quota is exhausted — a caller
        # condition, passed through like 401/403, not an auth-service outage.
        if response.status_code in (401, 403, 429):
            raise AuthRejected(response.status_code, response.content, response.headers.get("content-type"))
        if response.status_code != 200:
            logger.warning("auth-service validate returned HTTP %s", response.status_code)
            raise AuthUnavailable()

        h = response.headers
        tenant = (h.get("x-tenant-id") or "").strip()
        identity_fields = (h.get("x-agent-id"), h.get("x-agent-version-id"), h.get("x-run-id"))
        if h.get("x-auth-type") != "run" or not tenant.isdigit() or not all(identity_fields):
            raise AuthRejected(403, b'{"detail":"A run token is required"}', "application/json")
        return RunIdentity(
            tenant_id=int(tenant),
            agent_id=h["x-agent-id"],
            agent_version_id=h["x-agent-version-id"],
            run_id=h["x-run-id"],
            application_id=_positive_int(h.get("x-application-id")),
            api_key_id=_positive_int(h.get("x-api-key-id")),
            tier_id=(h.get("x-tier-id") or "").strip() or None,
            user_id=(h.get("x-user-id") or "").strip() or None,
        )
