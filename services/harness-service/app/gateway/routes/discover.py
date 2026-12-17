"""POST /internal/v1/discover (impl-contract.md §3.2), for platform-core registration/refresh."""

import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse

from app.gateway.core import error_codes as ec
from app.gateway.schemas import DiscoverRequest, DiscoverResponse
from app.gateway.services.discovery import DiscoveryFailed
from app.gateway.services.egress import EgressDenied
from app.gateway.state import GatewayState, get_state

router = APIRouter()


def require_internal_caller(
    x_internal_service_token: str = Header(default=""),
    state: GatewayState = Depends(get_state),
) -> None:
    expected = state.settings.internal_service_token or ""
    if not expected or not secrets.compare_digest(x_internal_service_token.encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="Forbidden")


@router.post(
    "/internal/v1/discover",
    response_model=DiscoverResponse,
    dependencies=[Depends(require_internal_caller)],
)
async def discover(body: DiscoverRequest, state: Annotated[GatewayState, Depends(get_state)]):
    try:
        return await state.discoverer.discover(body)
    except EgressDenied as exc:
        return JSONResponse(status_code=422, content={"error_code": ec.EGRESS_DENIED, "message": str(exc)})
    except DiscoveryFailed as exc:
        return JSONResponse(status_code=422, content={"error_code": ec.DISCOVERY_FAILED, "message": str(exc)})
