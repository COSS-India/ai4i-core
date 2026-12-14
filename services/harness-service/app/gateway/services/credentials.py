"""Upstream credential headers. Built from the binding only — never from the inbound request."""

import base64
from typing import Optional

from app.gateway.schemas import Credential


def credential_headers(credential: Optional[Credential]) -> dict[str, str]:
    if credential is None:
        return {}
    if credential.kind == "api_key_header":
        return {credential.header_name or "X-Api-Key": credential.secret}
    if credential.kind == "bearer":
        return {"Authorization": f"Bearer {credential.secret}"}
    # basic: the secret is "username:password"
    token = base64.b64encode(credential.secret.encode()).decode()
    return {"Authorization": f"Basic {token}"}
