"""PATCH /models/{model_id}/tool-capability: which model versions can call tools."""

from fastapi import APIRouter, Depends, Request

from app.core.exceptions import InsufficientPermissionsError
from app.core.permissions import is_admin
from app.dependencies.services import ModelService, get_model_service
from app.schemas.common import MessageMeta, error_responses
from app.schemas.model_management.model import ToolCapabilityUpdate, UpdateToolCapabilityResponse

router = APIRouter(tags=["Model Management"])


@router.patch("/models/{model_id}/tool-capability", responses=error_responses(403, 404))
async def update_model_tool_capability(
    model_id: str,
    payload: ToolCapabilityUpdate,
    request: Request,
    svc: ModelService = Depends(get_model_service),
) -> UpdateToolCapabilityResponse:
    """Set the tool-calling flags of one model version (``model_id`` names a
    single mm_models row). ADMIN only; set after the model passes the
    tool-calling harness."""
    if not is_admin(request):
        raise InsufficientPermissionsError()
    data = await svc.set_tool_capability(model_id, payload, request.headers.get("X-User-ID") or None)
    return UpdateToolCapabilityResponse(
        success=True, data=data, meta=MessageMeta(message=f"Tool capability updated for model '{model_id}'.")
    )
