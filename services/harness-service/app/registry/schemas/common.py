"""Response envelopes and error documentation shared by the registry routes."""

from typing import Any, Dict, Generic, TypeVar

from ai4i_core.exceptions import ErrorDetail
from pydantic import BaseModel, ConfigDict

_T = TypeVar("_T")


class SuccessResponse(BaseModel, Generic[_T]):
    success: bool
    data: _T


class SuccessResponseWithMeta(SuccessResponse):
    """``{"success": true, "data": ..., "meta": ...}``; route response classes
    override ``data`` and ``meta`` with concrete types."""

    meta: Any


class MessageMeta(BaseModel):
    """``meta`` of envelopes that only confirm an action: ``{"message": "..."}``."""

    message: str


class ErrorResponse(BaseModel):
    """Wire format of errors: ``{"detail": {code, message, timestamp}}``."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {"detail": {"message": "The requested resource could not be found.", "code": "NOT_FOUND",
                            "timestamp": 1735689600.0}}
            ]
        }
    )
    detail: ErrorDetail


_ERROR_DESCRIPTIONS = {
    400: "Bad request.",
    401: "Not authenticated.",
    403: "Not authorized.",
    404: "Not found.",
    409: "Conflict.",
    413: "Payload too large.",
    415: "Unsupported media type.",
    429: "Rate limit exceeded.",
    503: "Service unavailable.",
}


def error_responses(*status_codes: int) -> Dict[int, Dict[str, Any]]:
    """The common ``ErrorResponse`` schema for the given HTTP statuses (never 422,
    whose body differs between FastAPI's request validation and ValidationError)."""
    return {code: {"model": ErrorResponse, "description": _ERROR_DESCRIPTIONS[code]} for code in status_codes}
