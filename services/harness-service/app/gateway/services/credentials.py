"""Upstream credential headers. Built from the registry's stored key only, never from the inbound request."""

import base64
from typing import Optional

from app.gateway.schemas import Credential


def credential_headers(credential: Optional[Credential]) -> dict[str, str]:
    if credential is None:
        return {}
    if credential.scheme == "Bearer":
        value = f"Bearer {credential.secret}"
    elif credential.scheme == "Basic":
        value = "Basic " + base64.b64encode(credential.secret.encode()).decode()
    else:
        value = credential.secret
    return {credential.header_name: value}
