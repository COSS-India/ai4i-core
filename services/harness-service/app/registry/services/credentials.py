"""Tool API keys: encrypted at rest, decrypted here only for the gateway."""

from typing import Any, Dict, Optional

from ai4i_core.exceptions import AppError

from app.core import crypto
from app.registry.models.tool import ToolCredential
from app.registry.schemas.tool import ServerConfig


def encrypt(api_key: str) -> str:
    return crypto.encrypt(api_key, crypto.TOOL_CREDENTIAL_CONTEXT)


def credential_payload(cred: Optional[ToolCredential], config: ServerConfig) -> Optional[Dict[str, Any]]:
    """``{"header_name", "scheme", "secret"}`` for the gateway; None when the
    server takes no key or none is stored for the caller."""
    if cred is None or not config.auth_header:
        return None
    secret = crypto.decrypt(cred.api_key, crypto.TOOL_CREDENTIAL_CONTEXT)
    if secret is None:
        raise AppError(
            f"Tool credential {cred.id} cannot be decrypted.", code="CREDENTIAL_UNREADABLE", status_code=500
        )
    return {"header_name": config.auth_header, "scheme": config.auth_scheme, "secret": secret}
