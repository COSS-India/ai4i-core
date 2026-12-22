"""Encryption of tool credentials at rest (tool_credentials.secret_enc).

AES-256-GCM with a fresh random nonce per value and the context bound as
associated data. Key: the base64-encoded 32-byte HARNESS_CREDENTIALS_ENCRYPTION_KEY,
registered at startup with configure_key(). Stored as
``enc:v1:<urlsafe-base64(nonce || ciphertext)>``.
"""

from __future__ import annotations

import base64
import logging
import os
from functools import lru_cache
from typing import Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

logger = logging.getLogger(__name__)

_PREFIX = "enc:v1:"
_NONCE_LEN = 12
TOOL_CREDENTIAL_CONTEXT = b"tool_credential"
_KEY_SETTING = "HARNESS_CREDENTIALS_ENCRYPTION_KEY"

_configured_key: Optional[str] = None


class CredentialEncryptionError(RuntimeError):
    """The encryption key is missing or malformed."""


def configure_key(key: Optional[str]) -> None:
    global _configured_key
    _configured_key = key.strip() if isinstance(key, str) and key.strip() else None
    _cipher.cache_clear()


@lru_cache(maxsize=1)
def _cipher() -> AESGCM:
    if not _configured_key:
        raise CredentialEncryptionError(
            f"{_KEY_SETTING} is not set. Generate one with: "
            "python -c \"import base64,os;print(base64.b64encode(os.urandom(32)).decode())\""
        )
    try:
        key = base64.b64decode(_configured_key, validate=True)
    except ValueError as exc:
        raise CredentialEncryptionError(f"{_KEY_SETTING} must be base64-encoded.") from exc
    if len(key) != 32:
        raise CredentialEncryptionError(f"{_KEY_SETTING} decodes to {len(key)} bytes; AES-256-GCM requires 32.")
    return AESGCM(key)


def validate_key() -> None:
    """Build the cipher at startup, so a missing or malformed key fails there."""
    _cipher()


def encrypt(plaintext: Optional[str], context: bytes = TOOL_CREDENTIAL_CONTEXT) -> Optional[str]:
    if plaintext is None:
        return None
    nonce = os.urandom(_NONCE_LEN)
    ciphertext = _cipher().encrypt(nonce, plaintext.encode("utf-8"), context)
    return _PREFIX + base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")


def decrypt(token: Optional[str], context: bytes = TOOL_CREDENTIAL_CONTEXT) -> Optional[str]:
    """None-safe. A value that isn't ours or doesn't decrypt (rotated key,
    corrupted or unencrypted row) yields None."""
    if token is None:
        return None
    if not token.startswith(_PREFIX):
        logger.warning("%s is not in the %s format", context.decode("ascii"), _PREFIX)
        return None
    try:
        raw = base64.urlsafe_b64decode(token[len(_PREFIX):].encode("ascii"))
        return _cipher().decrypt(raw[:_NONCE_LEN], raw[_NONCE_LEN:], context).decode("utf-8")
    except (InvalidTag, ValueError):
        logger.warning("%s could not be decrypted: key rotated or value corrupted", context.decode("ascii"))
        return None
