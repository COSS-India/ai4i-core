"""Grant tenant.read permission back to MODERATOR role

MODERATOR should be able to read tenant details again — GET /api/v1/auth/tenants
and GET /api/v1/auth/tenants/{tenant_id} should no longer 403 for Moderator.

The gateway allows MODERATOR through those endpoints once tenant.read
(permission 41) is granted, same mechanism b2c3d4e5f6a7 used to revoke it
(AI4IDS-1748). list_tenants itself (platform-wide listing) also now accepts
RoleId.MODERATOR at the app layer — see tenant_service.list_tenants / the
list_tenants route — and get_tenant's enforce_scope already treats MODERATOR
as a system admin via TenantService.is_system_admin, so no further migration
is needed for the single-tenant GET to work platform-wide for a Moderator.

Idempotent: NOT EXISTS guarded, re-run-safe (same idiom as b2c3d4e5f6a7's
own downgrade()).

Revision ID: a6b7c8d9e0f1
Revises: 5ea5886e2aa0
Create Date: 2026-12-01 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a6b7c8d9e0f1'
down_revision: Union[str, None] = '5ea5886e2aa0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, None] = None

SEEDER_ID = "5eed0000-0000-0000-0000-000000000000"


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(sa.text("""
        INSERT INTO role_permission (role_id, permission_id, created_by)
        SELECT r.id, p.id, :seeder_id
        FROM roles r
        JOIN permissions p ON p.name = 'tenant.read'
        WHERE r.name = 'MODERATOR'
          AND NOT EXISTS (
              SELECT 1 FROM role_permission rp
              WHERE rp.role_id = r.id AND rp.permission_id = p.id
          )
    """), {"seeder_id": SEEDER_ID})


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(sa.text("""
        DELETE FROM role_permission
        WHERE role_id      = (SELECT id FROM roles       WHERE name = 'MODERATOR')
          AND permission_id = (SELECT id FROM permissions WHERE name = 'tenant.read')
    """))
