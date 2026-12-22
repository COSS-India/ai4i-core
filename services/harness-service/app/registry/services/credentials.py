"""A stored tool credential in plain text, for the tool gateway only."""

from typing import Any, Dict, Optional

from ai4i_core.exceptions import AppError

from app.core import crypto
from app.registry.models.tool import ToolCredential


def credential_payload(cred: Optional[ToolCredential]) -> Optional[Dict[str, Any]]:
    if cred is None:
        return None
    secret = crypto.decrypt(cred.secret_enc, crypto.TOOL_CREDENTIAL_CONTEXT)
    if secret is None:
        raise AppError(
            f"Tool credential {cred.id} cannot be decrypted.", code="CREDENTIAL_UNREADABLE", status_code=500
        )
    kind = getattr(cred.kind, "value", cred.kind)
    return {"kind": kind, "header_name": cred.header_name, "secret": secret}
