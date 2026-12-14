"""Internal endpoints — service-to-service calls, not exposed to end users."""

import logging
import secrets

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, ConfigDict

from app.core.config import settings
from app.core.constants import RUN_TOKEN_MAX_TTL_SECONDS, TokenType
from app.dependencies.auth import check_token_revocation
from app.core.exceptions import EntityNotFoundError
from app.dependencies.services import (
    get_api_key_service,
    get_cache_service,
    get_tenant_service,
    get_token_service,
)
from app.schemas.quota import TierReactivatedRequest
from app.schemas.run_token import RunTokenRequest, RunTokenResponse
from app.services.api_key_service import APIKeyService
from app.services.cache_service import CacheService
from app.services.tenant_service import TenantService
from app.services.token_service import TokenService

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Internal"])


@router.get("/tenant-plan/tenant-id/{tenant_id}")
async def get_tenant_plan(tenant_id: str, svc: TenantService = Depends(get_tenant_service)):
    try:
        tid = int(tenant_id)
    except (ValueError, TypeError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid tenant_id")
    try:
        return await svc.get_tenant_plan(tid)
    except EntityNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No plan found for tenant")


class BudgetExhaustedRequest(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{"exhausted": True}]})

    exhausted: bool


class QuotaExhaustedRequest(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{"inference_name": "nmt"}]})

    inference_name: str


@router.post("/ppu/api-key/{api_key_id}/budget-exhausted", status_code=status.HTTP_204_NO_CONTENT)
async def set_api_key_budget_exhausted(
    api_key_id: str,
    body: BudgetExhaustedRequest,
    svc: APIKeyService = Depends(get_api_key_service),
):
    """Scoped to one API Key, not a tenant — budget is tracked per key
    (budget_usage), so one key hitting its own ceiling must not block every
    other key under the same tenant. Is the Kafka billing consumer's
    intended notification target going forward — see
    set_budget_exhausted_deprecated_tenant_scoped below for the old
    /ppu/tenant/{tenant_id}/budget-exhausted path this replaces, kept
    temporarily so a rolling deploy doesn't drop the signal entirely.
    set_budget_exhausted_for_tenant (the tenant-wide fan-out) is also still
    used directly by TenantService for a budget revision's own recompute."""
    try:
        kid = int(api_key_id)
    except (ValueError, TypeError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid api_key_id")
    await svc.set_budget_exhausted_for_key(kid, body.exhausted)


@router.post("/ppu/tenant/{tenant_id}/budget-exhausted", status_code=status.HTTP_204_NO_CONTENT)
async def set_budget_exhausted_deprecated_tenant_scoped(
    tenant_id: str,
    body: BudgetExhaustedRequest,
    svc: APIKeyService = Depends(get_api_key_service),
):
    """DEPRECATED — thin compat alias, kept only so a rolling deploy doesn't
    404 an old-code kafka-consumers instance still posting here instead of
    /ppu/api-key/{id}/budget-exhausted. auth-service and kafka-consumers
    deploy separately, and _notify_auth treats any non-5xx/429 response
    (a 404 from a deleted route included) as permanent — no retry — so
    removing this route outright would silently drop every exhaustion
    signal an old-code consumer sends during that window, with no recovery
    until the tenant's next billed request happens to re-trigger it.

    Deliberately falls back to the OLD tenant-wide fan-out
    (set_budget_exhausted_for_tenant) rather than being a no-op: the old
    consumer's payload has no api_key_id to route to a specific key with
    anyway, so a temporary, imprecise flag (blocks every key under the
    tenant, not just the one that actually crossed its own ceiling — the
    exact bug set_budget_exhausted_for_key exists to fix) is still real
    enforcement for the rollout window, which a silent no-op would not be.

    Remove once kafka-consumers is confirmed running the version that
    posts to /ppu/api-key/{id}/budget-exhausted instead of this path.
    """
    try:
        tid = int(tenant_id)
    except (ValueError, TypeError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid tenant_id")
    logger.warning(
        "Deprecated /ppu/tenant/%s/budget-exhausted hit (exhausted=%s) — kafka-consumers is "
        "still posting the old tenant-scoped path; falling back to the tenant-wide fan-out "
        "until it's redeployed onto /ppu/api-key/{id}/budget-exhausted.",
        tenant_id, body.exhausted,
    )
    await svc.set_budget_exhausted_for_tenant(tid, body.exhausted)


@router.post("/ppu/tenant/{tenant_id}/quota-exhausted", status_code=status.HTTP_204_NO_CONTENT)
async def set_quota_exhausted(
    tenant_id: str,
    body: QuotaExhaustedRequest,
    svc: APIKeyService = Depends(get_api_key_service),
):
    try:
        tid = int(tenant_id)
    except (ValueError, TypeError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid tenant_id")
    await svc.set_quota_exhausted_for_tenant(tid, body.inference_name)


@router.post("/ppu/quota-reset", status_code=status.HTTP_204_NO_CONTENT,include_in_schema=False)
async def reset_monthly_quota(svc: APIKeyService = Depends(get_api_key_service)):
    """HDEL all quota-* fields from every active tenant API key hash.
    Called by the monthly cron on the 1st of each month.
    """
    await svc.reset_all_quota_fields()


@router.post("/ppu/tenant/{tenant_id}/quota-reset", status_code=status.HTTP_204_NO_CONTENT)
async def reset_tenant_quota(
    tenant_id: str,
    svc: APIKeyService = Depends(get_api_key_service),
):
    """HDEL all quota-* fields from this tenant's active API key hashes.
    Called after a tier reassignment, since ppu_quota_usage starts fresh
    under the new tier_id and any quota-exhausted flag set under the
    previous tier would otherwise stay stuck until the monthly cron.
    """
    try:
        tid = int(tenant_id)
    except (ValueError, TypeError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid tenant_id")
    await svc.clear_quota_flags_for_tenant(tid)


@router.post("/ppu/tier/reactivated", status_code=status.HTTP_204_NO_CONTENT)
async def notify_tier_reactivated(
    body: TierReactivatedRequest,
    svc: APIKeyService = Depends(get_api_key_service),
):
    """Clear quota-* exhaustion flags for the reactivated tier's tenants.

    Called by platform-core-service after a DEACTIVATED → ACTIVE transition so
    tenants don't keep receiving 429s from stale quota-exhausted flags set
    before the tier was paused.
    """
    for tenant_id in body.tenant_ids:
        await svc.clear_quota_flags_for_tenant(tenant_id)


# ── Agent run tokens (agent-runtime-service) ──────────────────────────────


async def _require_internal_service_token(
    x_internal_service_token: str = Header(default=""),
) -> None:
    """Shared-secret gate for the run-token endpoints. Fails closed when
    INTERNAL_SERVICE_SHARED_SECRET is unset."""
    secret = settings.internal_service_shared_secret
    expected = secret.get_secret_value() if secret else ""
    if not expected or not secrets.compare_digest(
        x_internal_service_token.encode(), expected.encode()
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")


@router.post(
    "/run-tokens",
    response_model=RunTokenResponse,
    dependencies=[Depends(_require_internal_service_token)],
)
async def mint_run_token(
    body: RunTokenRequest,
    tokens: TokenService = Depends(get_token_service),
    api_keys: APIKeyService = Depends(get_api_key_service),
    cache: CacheService = Depends(get_cache_service),
) -> RunTokenResponse:
    """Mint an agent run token. When api_key_id is set, the key must be live
    and belong to tenant_id (and application_id, if given); its value is
    recorded against run_id so /auth/validate can apply that key's
    budget/quota flags."""
    ttl = min(body.ttl_seconds, RUN_TOKEN_MAX_TTL_SECONDS)
    # A user-started run whose user logged out (or was demoted/deactivated, which
    # revokes all sessions) at or after the run began gets no new token.
    if body.user_id is not None and body.api_key_id is None and await check_token_revocation(
        None, TokenType.RUN, cache, user_id=str(body.user_id), issued_at=body.run_created_at.timestamp()
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="RUN_USER_SESSION_REVOKED")
    api_key_value = None
    if body.api_key_id is not None:
        key = await api_keys.get_by_id_for_scope(body.api_key_id, body.tenant_id)
        if (
            key is None
            or not key.is_active
            or key.is_expired()
            or (body.application_id is not None and key.application_id != body.application_id)
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="api_key_id is not a live key of this tenant/application",
            )
        api_key_value = key.api_key

    token, expires_at = tokens.create_run_token(
        tenant_id=body.tenant_id,
        user_id=str(body.user_id) if body.user_id else None,
        application_id=body.application_id,
        api_key_id=body.api_key_id,
        tier_id=body.tier_id,
        agent_id=str(body.agent_id),
        agent_name=body.agent_name,
        agent_version_id=str(body.agent_version_id),
        run_id=str(body.run_id),
        run_created_at=body.run_created_at,
        ttl_seconds=ttl,
    )
    if api_key_value is not None:
        await cache.set_run_api_key(str(body.run_id), api_key_value, ttl)
    return RunTokenResponse(token=token, expires_at=expires_at)


@router.post(
    "/runs/{run_id}/revoke",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(_require_internal_service_token)],
)
async def revoke_run(run_id: str, cache: CacheService = Depends(get_cache_service)):
    await cache.revoke_run(run_id)


@router.post(
    "/agents/{agent_id}/revoke",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(_require_internal_service_token)],
)
async def revoke_agent(agent_id: str, cache: CacheService = Depends(get_cache_service)):
    await cache.revoke_agent(agent_id)


@router.delete(
    "/agents/{agent_id}/revoke",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(_require_internal_service_token)],
)
async def unrevoke_agent(agent_id: str, cache: CacheService = Depends(get_cache_service)):
    await cache.unrevoke_agent(agent_id)
