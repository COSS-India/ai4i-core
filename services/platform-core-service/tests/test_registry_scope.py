"""The registry's row-visibility rules (scope.py) on their own: every write
is the owner's, and reads see another tenant's rows only when they opt in."""

import pytest

from app.core.exceptions import AppError, EntityNotFoundError, InsufficientPermissionsError
from app.repositories.agent_registry.visibility import ListQuery
from app.schemas.agent_registry.sharing import VisibilityUpdate
from app.services.agent_registry.scope import CallerScope, ensure_visible, ensure_writable, is_owned, is_public
from app.services.agent_registry.sharing import require_confirmation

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


class TestUnshareWarning:
    @pytest.mark.parametrize(
        "in_use, expected",
        [
            ((1, 1), "1 agent version of 1 other institution uses it"),
            ((3, 2), "3 agent versions of 2 other institutions use it"),
            ((0, 0), "Other institutions will no longer find or use it."),
        ],
    )
    def test_counts_read_as_plain_english(self, in_use, expected):
        body = VisibilityUpdate(visibility="private")
        with pytest.raises(AppError) as warned:
            require_confirmation(body, "Tool 'x'", in_use)
        assert warned.value.code == "CONFIRMATION_REQUIRED"
        assert expected in warned.value.message


class TestListCut:
    def test_rows_up_to_the_limit_are_returned_whole(self):
        assert ListQuery(limit=2).cut([1, 2]) == ([1, 2], False)

    def test_the_extra_row_is_dropped_and_reported(self, caplog):
        query = ListQuery(limit=2)
        assert query.fetch_limit == 3
        assert query.cut([1, 2, 3]) == ([1, 2], True)
        assert "REGISTRY_LIST_LIMIT" in caplog.text
