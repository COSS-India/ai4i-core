"""The registry's row-visibility rules (scope.py) on their own: every write
is the owner's, and reads see another tenant's rows only when they opt in."""

import pytest

from app.core.exceptions import EntityNotFoundError, InsufficientPermissionsError
from app.services.agent_registry.scope import CallerScope, ensure_visible, ensure_writable, is_owned, is_public

TENANT_A, TENANT_B = 11, 22
A = CallerScope(tenant_id=TENANT_A, is_admin=False, can_write=True, user_id="a")
ADMIN_A = CallerScope(tenant_id=TENANT_A, is_admin=True, can_write=True, user_id="admin")


class TestEnsureVisible:
    def test_own_and_global_rows_are_visible(self):
        ensure_visible(A, TENANT_A, "x")
        ensure_visible(A, None, "x")

    def test_another_tenants_row_is_404_unless_the_read_opts_in(self):
        with pytest.raises(EntityNotFoundError):
            ensure_visible(A, TENANT_B, "x")
        ensure_visible(A, TENANT_B, "x", shared=True)


class TestEnsureWritable:
    def test_own_row_is_writable(self):
        ensure_writable(A, TENANT_A, "x")

    def test_another_tenants_row_is_404_even_when_public(self):
        # ensure_writable has no ``shared`` opt-in: no caller can make it accept one.
        with pytest.raises(EntityNotFoundError):
            ensure_writable(A, TENANT_B, "x")
        with pytest.raises(EntityNotFoundError):
            ensure_writable(ADMIN_A, TENANT_B, "x")

    def test_global_row_needs_admin(self):
        with pytest.raises(InsufficientPermissionsError):
            ensure_writable(A, None, "x")
        ensure_writable(ADMIN_A, None, "x")


class TestHelpers:
    @pytest.mark.parametrize("value, expected", [("public", True), ("private", False), (None, False)])
    def test_is_public(self, value, expected):
        assert is_public(value) is expected

    def test_is_owned(self):
        assert is_owned(A, TENANT_A)
        assert not is_owned(A, TENANT_B)
        assert not is_owned(A, None)
