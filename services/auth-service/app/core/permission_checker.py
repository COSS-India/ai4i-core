"""
Shared permission checking — NO service-local permission logic allowed.

This is the single enforcement point for permission checks across all services.
"""

from typing import Optional, Union

# One permission id, or several of which the caller needs any one: an endpoint
# whose task is chosen by the request body (POST /api/v1/responses serves ASR
# or TTS by its `model`) can only require "one of them" here; the service that
# resolves the task then enforces the exact one.
RequiredPermission = Union[int, tuple[int, ...]]

# Process-wide fallback map (endpoint key → required permission). Auth-service
# and inference apps populate this once at startup after resolving names → DB IDs.
_GLOBAL_ENDPOINT_PERMISSION_MAP: dict[str, RequiredPermission] = {}


def parse_required_permission(value) -> RequiredPermission:
    """api_permissions.json's permissionRequired: an id, or a non-empty list
    of ids (any one of them is enough)."""
    if isinstance(value, list):
        if not value:
            raise ValueError("permissionRequired list must not be empty")
        return tuple(int(v) for v in value)
    return int(value)


def set_global_endpoint_permission_map(mapping: dict[str, RequiredPermission]) -> None:
    """Replace the process-wide endpoint → permission_id map."""
    _GLOBAL_ENDPOINT_PERMISSION_MAP.clear()
    _GLOBAL_ENDPOINT_PERMISSION_MAP.update(mapping)


def get_global_endpoint_permission_map() -> dict[str, RequiredPermission]:
    """Return a copy of the process-wide endpoint → permission_id map."""
    return dict(_GLOBAL_ENDPOINT_PERMISSION_MAP)


def endpoint_permission_map_loaded() -> bool:
    """True once the startup load populated the endpoint → permission map.

    Callers that must FAIL CLOSED when the mapping never loaded (e.g. the
    forward-auth anonymous path) check this instead of treating an empty map
    as "everything is public".
    """
    return bool(_GLOBAL_ENDPOINT_PERMISSION_MAP)


class PermissionChecker:
    """Checks if a user/API key has the required permission for an endpoint."""

    def __init__(self) -> None:
        self._api_permission_map: dict[str, int] = {}
        # Bucket index for path-template fallback: method -> seg_count -> [(seg_specs, perm)]
        # where seg_specs is a pre-built list of (segment, is_placeholder) tuples.
        # Lazily built and invalidated by (id, len) fingerprint of the source mapping.
        self._template_index: dict[str, dict[int, list]] = {}
        self._template_index_fp: tuple[int, int] = (0, 0)

    def _get_template_index(self, mapping: dict[str, str]) -> dict[str, dict[int, list]]:
        fp = (id(mapping), len(mapping))
        if fp == self._template_index_fp and self._template_index:
            return self._template_index

        index: dict[str, dict[int, list]] = {}
        for pattern, perm in mapping.items():
            method, sep, path = pattern.partition(":")
            if not sep:
                continue
            segs = path.rstrip("/").split("/")
            seg_specs = [
                (s, s.startswith("{") and s.endswith("}"))
                for s in segs
            ]
            index.setdefault(method.upper(), {}) \
                 .setdefault(len(segs), []) \
                 .append((seg_specs, perm))

        self._template_index = index
        self._template_index_fp = fp
        return index

    def get_required_permission(self, method: str, path: str) -> Optional[RequiredPermission]:
        """
        Look up the required permission for an endpoint.
        Supports exact match and path templates (e.g., /api-keys/{key_id}).
        """
        endpoint_key = f"{method.upper()}:{path}"

        mapping = self._api_permission_map or _GLOBAL_ENDPOINT_PERMISSION_MAP

        if not mapping:
            return None

        # 1. Exact match (fast path — most endpoints)
        if endpoint_key in mapping:
            return mapping[endpoint_key]

        # 2. Template match (for paths like /api-keys/{key_id})
        # Bucketed by (method, seg_count) to avoid scanning the whole map.
        method_upper = method.upper()
        path_segments = path.rstrip("/").split("/")
        candidates = self._get_template_index(mapping) \
            .get(method_upper, {}) \
            .get(len(path_segments), [])
        for seg_specs, perm in candidates:
            if all(
                is_placeholder or ps == rs
                for (ps, is_placeholder), rs in zip(seg_specs, path_segments)
            ):
                return perm

        return None

    @staticmethod
    def check_endpoint_access(
        required: RequiredPermission | str | None,
        user_permission_ids: list[int] | None = None,
    ) -> bool:
        """
        Shared endpoint permission check. Single source of truth.

        Compares the required permission_id (int) against the caller's
        permission_ids from their JWT claims; a tuple of ids is satisfied by
        any one of them. Endpoints without a required permission are public. ADMIN role gets all permissions in data
        (seeded), so no role-based bypass is needed here.
        """
        if required is None:
            return True

        if isinstance(required, tuple):
            return bool(user_permission_ids) and any(r in user_permission_ids for r in required)

        if isinstance(required, int) or (isinstance(required, str) and required.isdigit()):
            req_id = int(required)
            if user_permission_ids and req_id in user_permission_ids:
                return True

        return False

    @staticmethod
    def has_permission(required: str, user_permissions: list[str]) -> bool:
        """Check if the required permission is in the user's permission list."""
        if not required:
            return True
        return required in user_permissions

    @staticmethod
    def has_any_role(required_roles: list[str], user_roles: list[str]) -> bool:
        """Check if the user has any of the required roles."""
        return bool(set(required_roles) & set(user_roles))


# Module-level singleton — the ONE checker instance for this process. Its own
# _api_permission_map stays empty so lookups read the process-wide global map
# (populated once at startup by main.load_api_permissions). Import this instead
# of stashing a second copy on app.state or constructing ad-hoc instances.
permission_checker = PermissionChecker()
