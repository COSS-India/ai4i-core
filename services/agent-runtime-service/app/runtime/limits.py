"""Effective run limits: the agent spec's values, capped at the platform maxima (design §5.5)."""

# Values used when a published spec leaves a limit out (design §5.5 spec defaults).
SPEC_DEFAULTS = {
    "max_steps": 20,
    "max_tool_calls": 30,
    "max_input_tokens": 200_000,
    "max_output_tokens": 20_000,
    "max_wall_clock_s": 300,
    "max_same_call_repeats": 2,
}

PLATFORM_MAXIMA = {
    "max_steps": 50,
    "max_tool_calls": 100,
    "max_input_tokens": 1_000_000,
    "max_wall_clock_s": 600,
}


def effective_limits(spec: dict) -> dict:
    requested = (spec or {}).get("limits") or {}
    limits = {}
    for key, default in SPEC_DEFAULTS.items():
        value = requested.get(key)
        value = int(default if value is None else value)
        cap = PLATFORM_MAXIMA.get(key)
        limits[key] = min(value, cap) if cap is not None else value
    return limits
