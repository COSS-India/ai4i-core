"""Tool credential encryption (app/core/crypto.py)."""

import base64
import os

import pytest

from app.core import crypto

KEY = base64.b64encode(os.urandom(32)).decode()


@pytest.fixture(autouse=True)
def _restore_key():
    saved = crypto._configured_key
    yield
    crypto.configure_key(saved)


def test_round_trip_uses_a_fresh_nonce_per_value():
    crypto.configure_key(KEY)

    first, second = crypto.encrypt("s3cret"), crypto.encrypt("s3cret")

    assert first.startswith("enc:v1:") and second.startswith("enc:v1:")
    assert first != second
    assert crypto.decrypt(first) == crypto.decrypt(second) == "s3cret"


def test_none_passes_through():
    crypto.configure_key(KEY)

    assert crypto.encrypt(None) is None
    assert crypto.decrypt(None) is None


@pytest.mark.parametrize(
    "key, message",
    [
        (None, "is not set"),
        ("   ", "is not set"),
        ("not base64!", "must be base64-encoded"),
        (base64.b64encode(os.urandom(16)).decode(), "decodes to 16 bytes"),
    ],
    ids=["missing", "blank", "not-base64", "short"],
)
def test_startup_refuses_an_unusable_key(key, message):
    crypto.configure_key(key)

    with pytest.raises(crypto.CredentialEncryptionError, match=message):
        crypto.validate_key()


def test_another_key_cannot_read_the_value():
    crypto.configure_key(KEY)
    token = crypto.encrypt("s3cret")

    crypto.configure_key(base64.b64encode(os.urandom(32)).decode())

    assert crypto.decrypt(token) is None


def test_value_is_bound_to_its_context():
    crypto.configure_key(KEY)
    token = crypto.encrypt("s3cret", b"tool_credential")

    assert crypto.decrypt(token, b"llm_auth_token") is None


def test_tampered_value_is_rejected():
    crypto.configure_key(KEY)
    raw = bytearray(base64.urlsafe_b64decode(crypto.encrypt("s3cret")[len("enc:v1:"):]))
    raw[-1] ^= 0x01
    tampered = "enc:v1:" + base64.urlsafe_b64encode(bytes(raw)).decode()

    assert crypto.decrypt(tampered) is None


def test_malformed_value_is_rejected():
    crypto.configure_key(KEY)

    assert crypto.decrypt("enc:v1:%%%") is None
    assert crypto.decrypt("enc:v1:" + base64.urlsafe_b64encode(b"short").decode()) is None


def test_unencrypted_value_is_rejected():
    crypto.configure_key(KEY)

    assert crypto.decrypt("plain-secret") is None
