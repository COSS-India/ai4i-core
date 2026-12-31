"""fund reserved application budgets under already-budgeted institutions

AI4IDS-3975. An Application created with a budget % before its
Institution had a budget was stored with that % but no ₹ (NULL or ₹0).
The auth service now fills in the ₹ when the Institution gets its first
non-zero budget, but an Institution that already got one before that
fix shipped never reaches that path again, so its Applications stay
unfunded and every API key under them fails with
APPLICATION_BUDGET_NOT_SET.

This fills in the ₹ for those Applications, the same way the service
does on a first budget:
- only ACTIVE Applications with a % above 0 and a NULL or ₹0 budget,
  under an Institution whose budget is above ₹0;
- ₹ = Institution budget x % / 100, rounded down to the paisa;
- the reserved % is kept as it is.

An Institution is skipped (and logged) when the new amounts do not fit
in what its funded ACTIVE Applications have not already taken, so this
never over-allocates an Institution's budget. Those are left for an
admin to fix by hand.

Idempotent: a funded Application no longer matches, so a re-run does
nothing.

Revision ID: c3d9e5f1a7b2
Revises: a6b7c8d9e0f1
Create Date: 2026-12-31 00:00:00.000000

"""
import logging
from collections import defaultdict
from decimal import ROUND_DOWN, Decimal
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'c3d9e5f1a7b2'
down_revision: Union[str, None] = 'a6b7c8d9e0f1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, None] = None

logger = logging.getLogger("alembic.runtime.migration")

_PAISA = Decimal("0.01")


def upgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            """
            SELECT a.id, a.tenant_id, a.allocated_percentage, t.allocated_budget AS tenant_budget
            FROM applications a
            JOIN tenants t ON t.id = a.tenant_id
            WHERE a.status = 'ACTIVE'
              AND a.allocated_percentage > 0
              AND COALESCE(a.allocated_budget, 0) = 0
              AND t.allocated_budget > 0
            ORDER BY a.tenant_id, a.id
            FOR UPDATE OF a
            """
        )
    ).fetchall()
    if not rows:
        logger.info("c3d9e5f1a7b2: no reserved application budget(s) to fund.")
        return

    by_tenant = defaultdict(list)
    for row in rows:
        by_tenant[row.tenant_id].append(row)

    already_allocated = {
        r.tenant_id: Decimal(r.total)
        for r in conn.execute(
            sa.text(
                """
                SELECT tenant_id, COALESCE(SUM(allocated_budget), 0) AS total
                FROM applications
                WHERE status = 'ACTIVE' AND tenant_id = ANY(:ids)
                GROUP BY tenant_id
                """
            ),
            {"ids": list(by_tenant)},
        )
    }

    funded = 0
    for tenant_id, apps in by_tenant.items():
        tenant_budget = Decimal(apps[0].tenant_budget)
        amounts = {
            app.id: (tenant_budget * Decimal(app.allocated_percentage) / 100).quantize(
                _PAISA, rounding=ROUND_DOWN
            )
            for app in apps
        }
        remaining = tenant_budget - already_allocated.get(tenant_id, Decimal("0"))
        if sum(amounts.values()) > remaining:
            logger.warning(
                "c3d9e5f1a7b2: skipped tenant %s: reserved application(s) %s need ₹%s "
                "but only ₹%s of its ₹%s budget is left; fix these by hand.",
                tenant_id, sorted(amounts), sum(amounts.values()), remaining, tenant_budget,
            )
            continue
        for app_id, amount in amounts.items():
            conn.execute(
                sa.text(
                    "UPDATE applications SET allocated_budget = :amount, updated_at = now() "
                    "WHERE id = :id"
                ),
                {"amount": amount, "id": app_id},
            )
        funded += len(amounts)

    logger.info("c3d9e5f1a7b2: funded %d reserved application budget(s).", funded)


def downgrade() -> None:
    # Data fix: an Application funded here can't be told apart from one an
    # admin funded later, so downgrade does nothing.
    pass
