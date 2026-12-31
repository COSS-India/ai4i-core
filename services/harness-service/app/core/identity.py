"""Caller identity from forward-auth headers (set by auth-service /api/v1/auth/validate)."""

import re
import uuid
from typing import Optional

from ai4i_core.exceptions import AuthenticationRequiredError
from fastapi import Request

from app.repositories.runs import Identity


def _int(value: Optional[str], name: str, required: bool = False) -> Optional[int]:
    if value is None or value == "":
        if required:
            raise AuthenticationRequiredError(f"{name} header is required.")
        return None
    try:
        return int(value)
    except ValueError as exc:
        raise AuthenticationRequiredError(f"{name} header is not an integer.") from exc


ROLE_ADMIN = 1
ROLE_TENANT_ADMIN = 5

# Permission ids that grant a tenant-wide view of runs: the admin sentinel and TENANT ADMIN.
_TENANT_WIDE_PERMISSION_IDS = frozenset({ROLE_ADMIN, ROLE_TENANT_ADMIN})


def _permission_ids(raw: Optional[str]) -> set[int]:
    return {int(p) for p in re.findall(r"\d+", raw or "")}


def permission_ids(request: Request) -> set[int]:
    """Role ids from the gateway's X-Permission-IDS header."""
    return _permission_ids(request.headers.get("x-permission-ids"))


def get_identity(request: Request) -> Identity:
    h = request.headers
    raw_user = h.get("x-user-id")
    try:
        user_id = uuid.UUID(raw_user) if raw_user else None
    except ValueError as exc:
        raise AuthenticationRequiredError("X-User-ID header is not a UUID.") from exc
    return Identity(
        tenant_id=_int(h.get("x-tenant-id"), "X-Tenant-ID", required=True),
        user_id=user_id,
        application_id=_int(h.get("x-application-id"), "X-Application-ID"),
        api_key_id=_int(h.get("x-api-key-id"), "X-API-Key-ID"),
        tier_id=h.get("x-tier-id") or None,
        tenant_wide=bool(_permission_ids(h.get("x-permission-ids")) & _TENANT_WIDE_PERMISSION_IDS),
    )


def get_run_identity(request: Request) -> Identity:
    """The identity of a caller that starts runs: a user or an API key, as the
    run's token is minted for one of them (and billed or revoked through it)."""
    identity = get_identity(request)
    if identity.user_id is None and identity.api_key_id is None:
        raise AuthenticationRequiredError("Starting a run needs X-User-ID or X-API-Key-ID.")
    return identity


def get_api_key_identity(request: Request) -> Identity:
    """The identity of an API-key caller. A2A and thread history are API-only:
    the UI's Playground starts runs with the user's login through /runs only."""
    identity = get_identity(request)
    if identity.api_key_id is None:
        raise AuthenticationRequiredError("This endpoint needs an API key.")
    return identity
