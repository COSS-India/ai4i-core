"""Effective run limits: the agent spec's values, capped at the platform maxima (design §5.5)."""

from app.core.limits import SPEC_LIMIT_DEFAULTS, SPEC_LIMIT_MAXIMA


def effective_limits(spec: dict) -> dict:
    requested = (spec or {}).get("limits") or {}
    limits = {}
    for key, default in SPEC_LIMIT_DEFAULTS.items():
        value = requested.get(key)
        value = int(default if value is None else value)
        limits[key] = min(value, SPEC_LIMIT_MAXIMA[key])
    return limits
