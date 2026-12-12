"""Seed tools.* and agents.* permissions (150-156) and their role grants.

Revision ID: b3c9e2f7a1d4
Revises: a6b7c8d9e0f1
Create Date: 2026-12-12 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'b3c9e2f7a1d4'
down_revision: Union[str, None] = 'a6b7c8d9e0f1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, None] = None

SEEDER_ID = "5eed0000-0000-0000-0000-000000000000"

# (id, name, resource, action) — ids match auth-service/api_permissions.json.
PERMISSIONS = (
    (150, "tools.read", "tools", "read"),
    (151, "tools.write", "tools", "write"),
    (152, "tools.publish", "tools", "publish"),
    (153, "agents.read", "agents", "read"),
    (154, "agents.write", "agents", "write"),
    (155, "agents.publish", "agents", "publish"),
    (156, "agents.run", "agents", "run"),
)

_ALL = tuple(p[1] for p in PERMISSIONS)
_READ_AND_RUN = ("tools.read", "agents.read", "agents.run")

GRANTS = {
    "ADMIN": _ALL,
    "TENANT ADMIN": _ALL,
    "MODERATOR": _READ_AND_RUN,
    "USER": _READ_AND_RUN,
}


def upgrade() -> None:
    conn = op.get_bind()

    for perm_id, name, resource, action in PERMISSIONS:
        # Guarded on name only: an id already taken by another permission
        # fails on the primary key instead of silently granting nothing.
        conn.execute(
            sa.text("""
                INSERT INTO permissions (id, name, resource, action, created_by)
                SELECT :perm_id, :name, :resource, :action, :seeder_id
                WHERE NOT EXISTS (SELECT 1 FROM permissions WHERE name = :name)
            """),
            {"perm_id": perm_id, "name": name, "resource": resource, "action": action, "seeder_id": SEEDER_ID},
        )
    conn.execute(sa.text(
        "SELECT setval(pg_get_serial_sequence('permissions', 'id'),"
        " GREATEST((SELECT MAX(id) FROM permissions), :max_id))"
    ), {"max_id": max(p[0] for p in PERMISSIONS)})

    for role_name, names in GRANTS.items():
        conn.execute(
            sa.text("""
                INSERT INTO role_permission (role_id, permission_id, created_by)
                SELECT r.id, p.id, :seeder_id
                FROM roles r
                JOIN permissions p ON p.name = ANY(:names)
                WHERE r.name = :role_name
                  AND NOT EXISTS (
                      SELECT 1 FROM role_permission rp
                      WHERE rp.role_id = r.id AND rp.permission_id = p.id
                  )
            """),
            {"names": list(names), "role_name": role_name, "seeder_id": SEEDER_ID},
        )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(sa.text("""
        DELETE FROM role_permission
        WHERE permission_id IN (SELECT id FROM permissions WHERE name = ANY(:names))
    """), {"names": list(_ALL)})
    conn.execute(sa.text(
        "DELETE FROM permissions WHERE name = ANY(:names)"
    ), {"names": list(_ALL)})
