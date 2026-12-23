"""Tool discovery for registration and refresh, through the in-process tool
gateway (egress checks included); the registry never calls a tool upstream itself."""

from typing import Any, Dict, Optional

from ai4i_core.exceptions import AppError
from pydantic import ValidationError as PydanticValidationError

from app.core import errors as ec
from app.gateway.schemas import DiscoverRequest
from app.gateway.services.discovery import Discoverer, DiscoveryFailed, PythonToolInvalid
from app.gateway.services.egress import EgressDenied
from app.gateway.services.python_tools.client import PythonRunnerUnavailable
from app.registry.schemas.tool import DiscoverResult


async def discover(
    discoverer: Discoverer,
    *,
    source_type: str,
    endpoint_url: Optional[str],
    openapi_doc: Optional[Dict[str, Any]],
    credential: Optional[Dict[str, Any]],
    python_code: Optional[str] = None,
) -> DiscoverResult:
    """The discovered tool definitions; a refused or failed discovery is 422
    EGRESS_DENIED / DISCOVERY_FAILED, a rejected Python script 422 INVALID_PYTHON_TOOL,
    and 503 SERVICE_UNAVAILABLE when the Python tool runner can't check the script."""
    request = DiscoverRequest(
        source_type=source_type,
        endpoint_url=endpoint_url,
        openapi_doc=openapi_doc,
        python_code=python_code,
        credential=credential,
    )
    try:
        found = await discoverer.discover(request)
    except EgressDenied as exc:
        raise AppError(str(exc), code=ec.EGRESS_DENIED, status_code=422) from exc
    except DiscoveryFailed as exc:
        raise AppError(str(exc), code=ec.DISCOVERY_FAILED, status_code=422) from exc
    except PythonToolInvalid as exc:
        raise AppError(str(exc), code=ec.INVALID_PYTHON_TOOL, status_code=422) from exc
    except PythonRunnerUnavailable as exc:
        raise ec.UpstreamUnavailable(str(exc)) from exc
    try:
        return DiscoverResult.model_validate(found.model_dump(mode="json"))
    except PydanticValidationError as exc:
        raise AppError(
            f"Discovered tool definitions are invalid: {exc.errors(include_url=False, include_input=False)}",
            code=ec.DISCOVERY_FAILED,
            status_code=422,
        ) from exc
