"""
Token validation endpoint — called by APISIX via forward-auth on every
request through the gateway.

Two-step flow:
  1. Identify the caller (anonymous / hex API key / JWT) and validate the
     token if one is presented.
  2. Authorize: check the caller's permission_ids against the permission
     required by X-Original-Method:X-Original-URI.
"""

import base64
import binascii
import json
import logging
import time
from datetime import datetime
from urllib.parse import quote

from ai4i_core.ppu import get_catalogue
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

from app.core.config import settings
from app.core.constants import UNASSIGNED_TIER_ID, TokenType
from app.core.jwt_verifier import AuthClaims, JWTExpiredError, JWTVerificationError
from app.core.permission_checker import endpoint_permission_map_loaded, permission_checker
from app.core.redis import get_redis
from app.core.exceptions import AuthenticationRequiredError, InvalidAPIKeyError
from app.dependencies.auth import check_token_revocation, get_jwt_verifier
from app.schemas.api_key import ValidateAPIKeyResponse
from app.schemas.token import (
    TokenValidationResponse,
    ValidateTokenErrorResponse,
    ValidateTokenQuotaErrorResponse,
)
from app.services.api_key_service import APIKeyService
from app.services.cache_service import CacheService
from app.services import tier_lookup
from app.services.tenant_name_cache import tenant_name_cache
from app.utils.budget_window import is_budget_window_expired


def _cached_budget_window_is_expired(result: dict) -> bool:
    """True if this key's cached budget_effective_to (see
    APIKeyService._build_cache_payload) has already been reached — computed
    directly from the cached value, not a separately pushed boolean flag,
    so the result is correct on the very first request after the window
    lapses and for a tenant whose traffic never reaches Kafka billing at
    all (an unpriced service, or one that always costs 0 — both early-
    return in payperuse_consumer._bill_usage before ever notifying
    auth-service). An absent/empty value means no window was ever cached
    (a pre-fix key, or a tenant with no window) — never expired. A value
    that fails to parse is logged and treated as not-expired (fail open —
    a cache-corruption bug must not itself become an outage) rather than
    blocking every request for it.
    """
    raw = result.get("budget_effective_to")
    if not raw:
        return False
    try:
        budget_effective_to = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        logger.warning("Unparseable cached budget_effective_to=%r — treating as not expired", raw)
        return False
    return is_budget_window_expired(budget_effective_to)


async def _resolve_service(uri: str) -> dict | None:
    """Map X-Original-URI to its inference type, or None.

    Reads the database-backed catalogue instead of the bundled yaml, so a type
    an admin adds at runtime is enforceable without a release. The catalogue
    keeps a process-local snapshot with a TTL, so the warm path is still a dict
    lookup with no I/O — the same property the previous ``@lru_cache`` gave,
    minus the "cached until restart" part.

    Unknown paths (unified /api/v1/inference, try-it, audio passthrough)
    resolve to None, as before.

    None is also what a briefly-unreachable catalogue produces, and that
    degrades safely: it means "no per-service quota check, proceed". The
    budget-exhausted 429 above is unaffected (it reads the API-key hash, not the
    catalogue), and so is the X-Quota-Exhausted-Services header. So an outage
    here can under-enforce a per-service quota, but can never produce a spurious
    429 or an outage of its own.
    """
    return await get_catalogue().get_by_path(uri)


router = APIRouter(prefix="/auth", tags=["Validation"])


def is_jwt_strict(token: str) -> bool:
    """Return True only when token is a 3-part JWT with alg=RS256 in the header."""
    parts = token.split(".")
    if len(parts) != 3:
        return False
    try:
        padding = (4 - len(parts[0]) % 4) % 4
        header = json.loads(base64.urlsafe_b64decode(parts[0] + "=" * padding))
        return header.get("alg") == "RS256"
    except (binascii.Error, json.JSONDecodeError, UnicodeDecodeError, AttributeError) as exc:
        logger.debug("JWT header validation failed: %s", exc.__class__.__name__)
        return False


def _required_endpoint_permission(request: Request) -> tuple[bool, int | None]:
    """Look up the permission required for X-Original-Method:X-Original-URI.

    Returns:
      (False, None) — gateway didn't set X-Original-* (direct call) OR the
                      permission checker isn't loaded yet. Caller decides.
      (True,  None) — endpoint is public (no permission required).
      (True,  <id>) — endpoint requires this permission.
    """
    method = request.headers.get("X-Original-Method")
    uri = request.headers.get("X-Original-URI")
    if not (method and uri):
        return False, None
    # Fail closed while the endpoint→permission map hasn't loaded: "couldn't
    # look up" (False) — NOT "public" (True, None) — so anonymous access stays
    # denied if startup failed to load api_permissions.json.
    if not endpoint_permission_map_loaded():
        return False, None
    return True, permission_checker.get_required_permission(method, uri.split("?", 1)[0])


def _check_endpoint_permission(request: Request, permission_ids: list[int]) -> bool:
    """Authorize a caller's permission_ids against the endpoint's required perm.

    Allow when: gateway didn't signal an endpoint (direct call), OR the
    endpoint is public, OR the caller holds the required permission.
    """
    looked_up, required = _required_endpoint_permission(request)
    if not looked_up:
        return True
    return required is None or required in permission_ids


def _set_tenant_headers(response: Response, tenant_id: object) -> None:
    """Set X-Tenant-ID (numeric id) and X-Tenant-Name (organisation) on the response.

    X-Tenant-Name is what the observability middleware uses as the Prometheus
    ``tenant`` label value; it's resolved from the in-memory tenant_name_cache
    (no DB round trip on this hot path — see tenant_name_cache.py). Falls back
    to the id itself on a cache miss (e.g. a tenant created moments before this
    worker's next refresh) so the label is never empty for a real tenant.

    Starlette encodes header values as latin-1, but organisation names accept
    any Unicode letter (see _check_org_chars in schemas/tenant.py) — a name
    with e.g. Devanagari or Tamil characters would raise UnicodeEncodeError
    here and 500 the whole /validate call. Percent-encode it when it isn't
    latin-1 encodable; the observability middleware decodes it back.
    """
    response.headers["X-Tenant-ID"] = str(tenant_id)
    name = None
    try:
        name = tenant_name_cache.get_name(int(tenant_id))
    except (TypeError, ValueError):
        pass
    name = name or str(tenant_id)
    try:
        name.encode("latin-1")
    except UnicodeEncodeError:
        name = quote(name, safe="")
    response.headers["X-Tenant-Name"] = name


# Every header the gateway's forward-auth copies upstream from this response
# (APISIX upstream_headers). Forward-auth copies only the headers a response has,
# so each is sent, empty when the caller has none: a value the client sent itself
# never reaches a service. Readers treat empty as absent.
_FORWARDED_HEADERS = (
    "X-User-ID", "X-Auth-Type", "X-User-Plan", "X-Rate-Limit", "X-Tier-ID", "X-API-Key-ID", "X-Application-ID",
    "X-Tenant-ID", "X-Tenant-Name", "X-Permission-IDS", "X-Budget-Exhausted", "X-Quota-Exhausted",
    "X-Quota-Exhausted-Services",
)


def _extract_token(request: Request) -> str:
    """Pull the bearer token from the Authorization header, or empty string."""
    raw = request.headers.get("Authorization", "").strip()
    if raw.lower().startswith("bearer "):
        return raw[7:].strip()
    return raw


def _unauthenticated(reason: str) -> JSONResponse:
    """The one 401 body for every "we could not identify this caller" case —
    a malformed/garbage token, an expired or revoked JWT, or an unknown/
    revoked API key. Per the agreed auth-response contract: 401 means we
    couldn't identify the caller at all, and the client only ever sees that
    much — never *why* (expired vs invalid vs revoked vs wrong format).
    Disclosing which specific check failed would let a caller probe the
    difference between "this token doesn't exist" and "this token exists
    but is expired/revoked", which is exactly the kind of detail an
    authentication boundary shouldn't leak.

    `reason` is never sent to the client — it's logged here only, so the
    real cause is still available in auth-service's own logs for debugging,
    same as every other place in this codebase that fails safe/generic
    towards the caller but loud towards operators."""
    logger.info("Authentication failed | reason=%s", reason)
    return JSONResponse(
        status_code=401,
        content=ValidateTokenErrorResponse(
            error="UNAUTHENTICATED",
            message="Authentication failed.",
        ).model_dump(),
    )


def _forbidden() -> JSONResponse:
    """The one 403 body: the caller is known but may not use this endpoint."""
    return JSONResponse(
        status_code=403,
        content=ValidateTokenErrorResponse(
            error="INSUFFICIENT_PERMISSIONS",
            message="You do not have permission to access this endpoint.",
        ).model_dump(),
    )


# ── Per-token-type validators ─────────────────────────────────────────────


def _validate_anonymous(request: Request) -> Response:
    """No token: allow only when X-Original-* point at a public endpoint."""
    looked_up, required = _required_endpoint_permission(request)
    if looked_up and required is None:
        resp = JSONResponse(
            content=TokenValidationResponse(valid=True).model_dump(),
            headers=dict.fromkeys(_FORWARDED_HEADERS, ""),
        )
        return resp
    raise AuthenticationRequiredError()


async def _enforce_api_key_ppu(
    result: dict,
    request: Request,
    cache_svc: CacheService,
) -> tuple[JSONResponse | None, int | None, list[str]]:
    """Tier / budget / quota gate for a validated API-key cache hash.

    Returns (rejection, tier rate limit, exhausted service names); rejection
    is None when the request may proceed. Shared by the API-key path and
    run tokens started from an API key.
    """
    # ── Tier status check — runs before budget/quota ────────────────────────
    # A paused tier outranks an exhausted quota: reporting "quota exceeded" for
    # a suspended tenant sends them chasing the wrong thing. 403, not 429 —
    # this is not a rate condition that clears on retry.
    # API-key hashes only (API-key path and API-key-originated run tokens);
    # JWT emits an empty tier_id and skips this block.
    # Fails open: an unknown tier (cache not yet loaded) is treated as ACTIVE.
    _tier_id = result.get("tier_id")
    # Tier explicitly removed (DELETE /auth/tenants/{id}/tier). Must be
    # rejected here: passing it through would emit X-Tier-ID="", which
    # inference-service treats as "no tier restriction". An ABSENT tier_id
    # (legacy pre-tier key) is not this case and keeps being served.
    if "tier_id" in result and _tier_id == UNASSIGNED_TIER_ID:
        return JSONResponse(
            status_code=403,
            content=ValidateTokenErrorResponse(
                error="NO_ACTIVE_TIER",
                message="Your institution has no tier assigned. Please contact your administrator.",
            ).model_dump(),
        ), None, []
    # Redis, then the platform-core DB on a miss; still unknown ⇒ ACTIVE (fail open).
    tier_status, rate_limit = await tier_lookup.get_tier(_tier_id, cache_svc) if _tier_id else (None, None)
    if tier_status is not None and tier_status != "ACTIVE":
        return JSONResponse(
            status_code=403,
            content=ValidateTokenErrorResponse(
                error="TIER_DEACTIVATED",
                message="Your tier has been deactivated. Please contact your administrator.",
            ).model_dump(),
        ), None, []

    # ── PPU enforcement — decided HERE, not in APISIX ──────────────────────
    # APISIX only forward-auths (and rate-limits); a 429 from this endpoint
    # flows through the gateway to the client unchanged. The exhaustion flags
    # are written onto the API-key record by the billing consumer.
    exhausted_services = sorted(
        k[len("quota-"):]
        for k, v in result.items()
        if k.startswith("quota-") and v == "1"
    )
    quota_header = {"X-Quota-Exhausted-Services": ",".join(exhausted_services)}

    if _cached_budget_window_is_expired(result):
        # Checked before budget-exhausted: a lapsed effective window is a
        # harder stop than running out of budget within an otherwise-valid
        # one — 403 (the request is outside what was ever authorized), not
        # 429 (would imply "try again once the period resets", which isn't
        # true here without an admin renewing the window via PATCH
        # /auth/tenants/{id}/budget). Computed directly from budget_effective_to
        # in the cached payload (see _cached_budget_window_is_expired) —
        # deterministic on the very first request after the window lapses,
        # unlike a flag someone else would have to have pushed first.
        return JSONResponse(
            status_code=403,
            content=ValidateTokenErrorResponse(
                error="BUDGET_EXPIRED",
                message="Tenant's budget effective window has ended.",
            ).model_dump(),
        ), None, []

    if result.get("budget-exhausted") == "1":
        return JSONResponse(
            status_code=429,
            content=ValidateTokenQuotaErrorResponse(
                error="BUDGET_EXHAUSTED",
                message="Tenant budget is exhausted for the current billing period.",
            ).model_dump(exclude_none=True),
            headers=quota_header,
        ), None, []

    service = await _resolve_service(request.headers.get("X-Original-URI", ""))
    if service and service["name"] in exhausted_services:
        return JSONResponse(
            status_code=429,
            content=ValidateTokenQuotaErrorResponse(
                error="QUOTA_EXCEEDED",
                message=f"Quota exhausted for service '{service['name']}' in the current billing period.",
                service=service["name"],
            ).model_dump(),
            headers=quota_header,
        ), None, []

    return None, rate_limit, exhausted_services


async def _validate_api_key(
    token: str,
    request: Request,
    response: Response,
    api_key_svc: APIKeyService,
    cache_svc: CacheService,
) -> Response:
    """Hex API key path — Redis-only validation, then endpoint authz."""
    try:
        result = await api_key_svc.validate_api_key(token)
    except InvalidAPIKeyError:
        return _unauthenticated("INVALID_API_KEY")

    # validate_api_key() returns {"valid": False, ...} rather than raising
    # when the token isn't even hex-key shaped (wrong length/charset) — catch
    # that here so it doesn't fall through the rest of this function as if it
    # were a valid result (no user_id ⇒ X-User-ID silently never set).
    if result.get("valid") is False:
        return _unauthenticated(result.get("message") or "INVALID_API_KEY_FORMAT")

    permission_ids = result.get("permissions") or result.get("permission_ids") or []
    if not _check_endpoint_permission(request, permission_ids):
        return _forbidden()

    application_id = result.get("application_id")
    api_key_id = result.get("id")
    tenant_id = result.get("tenant_id")

    rejection, rate_limit, exhausted_services = await _enforce_api_key_ppu(result, request, cache_svc)
    if rejection is not None:
        return rejection

    created_by = result.get("user_id")
    if created_by:
        response.headers["X-User-ID"] = str(created_by)
    if application_id:
        response.headers["X-Application-ID"] = str(application_id)
    if api_key_id:
        response.headers["X-API-Key-ID"] = str(api_key_id)
    # No X-User-Plan header: the plan is fully derivable from X-Auth-Type
    # (api_key ⇒ P2, jwt ⇒ P1) and nothing consumes it.
    response.headers["X-Tier-ID"] = result.get("tier_id") or ""
    # The gateway counts requests against this; absent means its own default applies.
    if rate_limit is not None:
        response.headers["X-Rate-Limit"] = str(rate_limit)
    # Informational — always set, unconditionally (empty when nothing is exhausted).
    response.headers["X-Quota-Exhausted-Services"] = ",".join(exhausted_services)

    response.headers["X-Auth-Type"] = "api_key"
    response.headers["X-Permission-IDS"] = "[" + ",".join(str(p) for p in permission_ids) + "]"
    if tenant_id:
        _set_tenant_headers(response, tenant_id)
    return ValidateAPIKeyResponse(valid=True, application_id=application_id, permission_ids=permission_ids, user_id=created_by)


def _run_route_allowed(request: Request) -> bool:
    """(X-Original-Method, X-Original-URI path) is in RUN_TOKEN_ALLOWED_ROUTES.
    Missing headers never match."""
    method = request.headers.get("X-Original-Method")
    uri = request.headers.get("X-Original-URI")
    if not (method and uri):
        return False
    return (method.upper(), uri.split("?", 1)[0]) in settings.run_token_routes


async def _validate_run_api_key(
    api_key_svc: APIKeyService, run_id: str, api_key_id: int, api_key_value: str, ttl_seconds: int
) -> dict | None:
    """Validate the run's originating key. The key may have been rotated since
    mint (the run holds key id K, not a value): re-read K's current value once
    before refusing. None when the key is no longer valid."""
    try:
        return await api_key_svc.validate_api_key(api_key_value)
    except InvalidAPIKeyError:
        pass
    api_key_value = await api_key_svc.refresh_run_api_key_value(run_id, api_key_id, ttl_seconds=ttl_seconds)
    if not api_key_value:
        return None
    try:
        return await api_key_svc.validate_api_key(api_key_value)
    except InvalidAPIKeyError:
        return None


async def _authorize_run_api_key(
    raw: dict, request: Request, api_key_svc: APIKeyService, cache_svc: CacheService
) -> tuple[Response | None, dict | None, list[str] | None]:
    """Gate a run on its originating API key: the key must be live, allowed on
    the route and within its tier/budget/quota. Returns (rejection, key data,
    exhausted services); the last two only mean something without a rejection."""
    run_id = raw["run_id"]
    api_key_id = raw["api_key_id"]
    ttl_seconds = max(int(raw.get("exp", 0)) - int(time.time()), 1)
    api_key_value = await api_key_svc.run_api_key_value(run_id, int(api_key_id), ttl_seconds=ttl_seconds)
    if not api_key_value:
        return _unauthenticated("RUN_API_KEY_UNKNOWN"), None, None
    result = await _validate_run_api_key(api_key_svc, run_id, int(api_key_id), api_key_value, ttl_seconds)
    if result is None or result.get("valid") is False or str(result.get("id")) != str(api_key_id):
        return _unauthenticated("INVALID_API_KEY"), None, None
    # The run can reach no route the originating key itself could not.
    if not _check_endpoint_permission(request, result.get("permissions") or result.get("permission_ids") or []):
        return _forbidden(), None, None
    rejection, _, exhausted_services = await _enforce_api_key_ppu(result, request, cache_svc)
    return rejection, result, exhausted_services


def _set_run_headers(
    response: Response, raw: dict, key_data: dict | None, exhausted_services: list[str] | None
) -> None:
    """Identity headers for an accepted run token."""
    if raw.get("user_id"):
        response.headers["X-User-ID"] = str(raw["user_id"])
    for header, claim in (
        ("X-Application-ID", "application_id"),
        ("X-API-Key-ID", "api_key_id"),
        ("X-Tier-ID", "tier_id"),
    ):
        if raw.get(claim) is not None:
            response.headers[header] = str(raw[claim])
    if key_data is not None and key_data.get("tier_id"):
        # The key's current tier, the one the tier gate above checked, so quota is
        # charged to the same tier it was checked against even if it changed mid-run.
        response.headers["X-Tier-ID"] = str(key_data["tier_id"])
    if exhausted_services is not None:
        response.headers["X-Quota-Exhausted-Services"] = ",".join(exhausted_services)
    response.headers["X-Auth-Type"] = TokenType.RUN
    response.headers["X-Permission-IDS"] = "[]"
    response.headers["X-Agent-ID"] = str(raw["agent_id"])
    if raw.get("agent_name"):
        response.headers["X-Agent-Name"] = str(raw["agent_name"])
    response.headers["X-Agent-Version-ID"] = str(raw.get("agent_version_id") or "")
    response.headers["X-Run-ID"] = str(raw["run_id"])
    # The gateway's own run rate class, not the caller's tier limit.
    response.headers["X-Rate-Limit"] = str(settings.run_rate_limit)


async def _validate_run(
    claims: AuthClaims,
    request: Request,
    response: Response,
    api_key_svc: APIKeyService,
    cache_svc: CacheService,
) -> Response:
    """Agent run token — revocation, route allowlist, then the originating
    API key's tier/budget/quota gate when the run was started from one."""
    raw = claims.raw
    run_id = raw.get("run_id")
    agent_id = raw.get("agent_id")
    if not (run_id and agent_id):
        return _unauthenticated("TOKEN_INVALID")
    if await cache_svc.is_run_revoked(run_id, agent_id):
        return _unauthenticated("TOKEN_REVOKED")

    # sub is agent:{id}; global logout keys off the originating user_id claim.
    # A run started from an API key belongs to the key, not to the user who
    # created it (that user_id is only the key's created_by): logout does not
    # end it, exactly as it does not end the key's own requests.
    user_id = raw.get("user_id")
    api_key_id = raw.get("api_key_id")
    if api_key_id is None and await check_token_revocation(
        None, claims.token_type, cache_svc, user_id=user_id, issued_at=raw.get("run_created_at")
    ):
        return _unauthenticated("TOKEN_REVOKED")

    if not _run_route_allowed(request):
        return _forbidden()

    key_data = None
    exhausted_services = None
    if api_key_id is not None:
        rejection, key_data, exhausted_services = await _authorize_run_api_key(raw, request, api_key_svc, cache_svc)
        if rejection is not None:
            return rejection

    _set_run_headers(response, raw, key_data, exhausted_services)
    tenant_id = raw.get("tenant_id")
    if tenant_id is not None:
        _set_tenant_headers(response, tenant_id)
    return TokenValidationResponse(
        valid=True,
        user_id=user_id,
        tenant_id=str(tenant_id) if tenant_id is not None else None,
        permission_ids=[],
        token_type=TokenType.RUN,
    )


async def _validate_jwt(
    token: str,
    request: Request,
    response: Response,
    cache_svc: CacheService,
) -> Response:
    """JWT path — verify signature, check revocation, then endpoint authz."""
    try:
        claims = await get_jwt_verifier().verify(token)
    except JWTExpiredError:
        return _unauthenticated("TOKEN_EXPIRED")
    except JWTVerificationError:
        return _unauthenticated("TOKEN_INVALID")

    if claims.token_type == TokenType.RUN:
        return await _validate_run(claims, request, response, APIKeyService(None, cache_svc), cache_svc)

    # Not gated on claims.token_id: access tokens carry `jti`, not `token_id`
    # (only api_key tokens set token_id) — the global-logout check below keys
    # off user_id/issued_at instead, so it must run for access tokens too.
    if await check_token_revocation(
        claims.token_id,
        claims.token_type,
        cache_svc,
        user_id=str(claims.user_id) if claims.user_id else None,
        issued_at=claims.raw.get("iat"),
    ):
        return _unauthenticated("TOKEN_REVOKED")

    if not _check_endpoint_permission(request, claims.permission_ids):
        return _forbidden()

    if claims.user_id:
        response.headers["X-User-ID"] = str(claims.user_id)
    response.headers["X-Tier-ID"] = ""
    response.headers["X-Auth-Type"] = claims.token_type
    response.headers["X-Permission-IDS"] = "[" + ",".join(str(p) for p in claims.permission_ids) + "]"
    if claims.tenant_id:
        _set_tenant_headers(response, claims.tenant_id)
    # Permission id 1 is the "admin" sentinel (only the ADMIN role holds it).
    # Forward a trusted flag so upstream services can widen scope (e.g. cross-tenant
    # trace access) without re-resolving roles or hitting the DB.
    return TokenValidationResponse(
        valid=True,
        user_id=claims.user_id,
        username=claims.username,
        tenant_id=claims.tenant_id,
        permission_ids=claims.permission_ids,
        roles=claims.roles,
        token_type=claims.token_type,
    )


# APISIX forward-auth issues GET; the original client method travels in
# X-Original-Method. Don't add POST defensively — no caller uses it, and
# silent 405s on config drift are easier to spot.
@router.get(
    "/validate",
    response_model=TokenValidationResponse | ValidateAPIKeyResponse,
    responses={
        401: {
            "model": ValidateTokenErrorResponse,
            "description": (
                "The caller could not be identified at all — no token, or a "
                "token that's malformed, unreadable, expired, revoked, or "
                "otherwise unrecognisable (this covers both JWTs and API "
                "keys). Body is the generic {valid: false, error: "
                "\"UNAUTHENTICATED\", message: \"Authentication failed.\"} — "
                "deliberately the SAME body for every one of those cases: "
                "the specific reason is intentionally not disclosed to the "
                "caller (it would otherwise let someone probe, e.g., "
                "'expired' vs 'revoked' vs 'wrong format'), and is only "
                "logged server-side. The one exception is a request with no "
                "token at all, which instead raises AuthenticationRequiredError "
                "and renders as the platform's {detail: {code, message, "
                "timestamp}} envelope — a different shape, but equally "
                "generic content."
            ),
        },
        403: {
            "model": ValidateTokenErrorResponse,
            "description": "Caller is authenticated but lacks permission for X-Original-Method/URI.",
        },
        429: {
            "model": ValidateTokenQuotaErrorResponse,
            "description": "PPU tenant budget or service quota is exhausted.",
        },
    },
)
async def validate_token(
    request: Request,
    response: Response,
    redis=Depends(get_redis),
):
    """
    No DB dependency is declared on this route at all — it's the gateway
    forward-auth hot path, hit on every request. On a Redis miss, the API-key
    branch opens its own short-lived DB session internally (see
    APIKeyService._resolve_from_db_or_tombstone) instead of one being wired
    in here for every call.
    """
    token = _extract_token(request)
    if not token:
        return _validate_anonymous(request)

    # Every path below overwrites the headers its caller has (see _FORWARDED_HEADERS).
    for header in _FORWARDED_HEADERS:
        response.headers[header] = ""
    cache_svc = CacheService(redis)

    if is_jwt_strict(token):
        return await _validate_jwt(token, request, response, cache_svc)

    api_key_svc = APIKeyService(None, cache_svc)
    return await _validate_api_key(token, request, response, api_key_svc, cache_svc)
