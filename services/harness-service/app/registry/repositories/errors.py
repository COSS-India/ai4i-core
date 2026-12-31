"""Errors raised by the registry repositories."""

from ai4i_core.exceptions import AppError


def version_immutable(entity: str, version: int, status) -> AppError:
    """409 for an edit of a non-draft (published, deprecated, retired) version."""
    status_value = getattr(status, "value", status)
    return AppError(
        f"{entity} {version} is {status_value}; only draft versions can be changed.",
        code="VERSION_IMMUTABLE",
        status_code=409,
    )
