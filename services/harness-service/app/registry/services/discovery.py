"""Tool discovery for registration and refresh, through the in-process tool
gateway (egress checks included); the registry never calls a tool upstream itself."""

from typing import Any, Dict, Optional

from ai4i_core.exceptions import AppError
from pydantic import ValidationError as PydanticValidationError

from app.gateway.core import error_codes as ec
from app.gateway.schemas import DiscoverRequest
from app.gateway.services.discovery import Discoverer, DiscoveryFailed
from app.gateway.services.egress import EgressDenied
from app.registry.schemas.tool import DiscoverResult


async def discover(
    discoverer: Discoverer,
    *,
    source_type: str,
    endpoint_url: str,
    openapi_doc: Optional[Dict[str, Any]],
    credential: Optional[Dict[str, Any]],
) -> DiscoverResult:
    """The discovered tool definitions; a refused or failed discovery is 422
    EGRESS_DENIED / DISCOVERY_FAILED."""
    request = DiscoverRequest(
        source_type=source_type, endpoint_url=endpoint_url, openapi_doc=openapi_doc, credential=credential
    )
    try:
        found = await discoverer.discover(request)
    except EgressDenied as exc:
        raise AppError(str(exc), code=ec.EGRESS_DENIED, status_code=422) from exc
    except DiscoveryFailed as exc:
        raise AppError(str(exc), code=ec.DISCOVERY_FAILED, status_code=422) from exc
    try:
        return DiscoverResult.model_validate(found.model_dump(mode="json"))
    except PydanticValidationError as exc:
        raise AppError(
            f"Discovered tool definitions are invalid: {exc.errors(include_url=False, include_input=False)}",
            code=ec.DISCOVERY_FAILED,
            status_code=422,
        ) from exc
