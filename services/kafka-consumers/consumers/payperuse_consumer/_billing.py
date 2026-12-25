"""Billing helpers for the pay-per-use Kafka consumer."""
import json
import time
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Optional

from ai4i_core.bootstrap import get_redis_client
from ai4i_core.logging import get_logger
from confluent_kafka.cimpl import Message
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from consumers.payperuse_consumer.config import Constants

logger = get_logger(__name__)


@dataclass
class ServicePricing:
    task_type: str   # "llm", "asr", "nmt" — maps to inference_name
    unit_rate: Optional[Decimal]       # ₹ per single raw unit (preferred)
    cost_per_unit: Optional[Decimal]   # ₹ per unit_size units (fallback). LLM: input token price
    unit_size: Optional[int]           # scaling divisor
    # LLM only, ₹ per unit_size tokens. None (non-LLM, or a cache entry from
    # before these existed) means "price like input" — see calculate_llm_cost.
    cached_input_cost_per_unit: Optional[Decimal] = None
    output_cost_per_unit: Optional[Decimal] = None


@dataclass
class LlmCost:
    """One LLM request's cost by token category; total is what's charged."""
    input_cost: Decimal
    cached_input_cost: Decimal
    output_cost: Decimal

    @property
    def total(self) -> Decimal:
        return self.input_cost + self.cached_input_cost + self.output_cost


@dataclass
class TenantBudgetStatus:
    """Tenant-level budget position — SUM of every API key's own
    budget_usage.api_key_budget_used under this tenant (across every
    Application it has), against tenants.allocated_budget itself — the
    SAME ceiling the usage dashboard reports (platform-core-service's
    get_tenant_budgets, usage_repository.py: "budget_limit =
    tenants.allocated_budget"). ``used`` is always a real Decimal (0 when
    the tenant has no keys yet); ``snap`` mirrors
    BillingWriteResult.api_key_budget_snap's "None = no ceiling configured,
    don't enforce" convention. ``effective_from``/``effective_to`` are the
    tenant's current budget window (tenants.budget_effective_from/_to,
    nullable) — fed into keys.budget_subject() so a renewed or reactivated
    window gets its own ledger row instead of staying claimed at whatever
    band the previous window last reached."""
    used: Decimal
    snap: Optional[Decimal]
    effective_from: Optional[datetime] = None
    effective_to: Optional[datetime] = None


async def fetch_tenant_budget_status(
    auth_db: AsyncSession, core_db: AsyncSession, tenant_id: str,
) -> Optional[TenantBudgetStatus]:
    """Tenant-level budget used/ceiling for BUDGET_THRESHOLD/BUDGET_EXHAUSTED
    (design change: exhaustion and threshold-crossing are tenant-level
    events now — the tenant's ENTIRE pooled budget must be used up, not one
    individual API key's/Application's own allocation — see handler.py's
    _publish_usage_crossing_events). Computed fresh on every call, no cache:
    this runs once per billed message, right after that message's own
    budget_usage row already committed, so the SUM below always reflects
    this debit.

    Mirrors platform-core-service's own get_tenant_budgets
    (usage_repository.py) and auth-service's _sync_ppu_wallet_and_exhaustion
    (tenant_service.py) — same reconstruction, same two-database split,
    and (this is the part an earlier version of this function got wrong —
    see below) the SAME formula for the ceiling: tenants.allocated_budget
    and the tenant's api_key ids live in ai4iplatform_auth (``auth_db`` —
    this consumer's second, named "auth" connection, see main.py); the
    actual spend lives locally in this consumer's own DB, in budget_usage
    (``core_db``), keyed by api_key_id.

    Revoked keys are deliberately NOT filtered out of the ``used`` sum —
    same reasoning as _sync_ppu_wallet_and_exhaustion: a revoked key's
    past spend still counts against the tenant's allocated_budget; it
    just can't accumulate any more (nothing bills against a revoked key
    going forward).

    ``snap`` is tenants.allocated_budget directly — NOT the SUM of the
    tenant's keys' own api_key_budget_snap. An earlier version of this
    function used that SUM instead, on the theory that Application
    allocations are only rejected when their percentages would exceed
    100% (never when they undershoot it), so a tenant can have less than
    its full allocated_budget actually assigned to any key, and comparing
    against the raw allocated_budget could then make BUDGET_EXHAUSTED
    unreachable in that case. But that made this function disagree with
    every other place that reports "the tenant's budget" — confirmed live:
    a tenant with allocated_budget=5000 and exactly one Key allocated 50%
    of it (2500) produced a BUDGET_EXHAUSTED email reporting "INR 2500" as
    the tenant's budget, while the usage dashboard correctly showed 5000 —
    the SUM-of-snaps version was silently reporting a partial, per-key-
    shaped number as if it were the tenant's real ceiling, and would keep
    doing so for any tenant whose full budget isn't 100% delegated to
    Keys yet (the common case, not an edge case). Matching the dashboard's
    number is worth more than closing that one theoretical gap; if "every
    Key is individually maxed out but the tenant technically has
    unallocated headroom" needs its own signal later, that should be a
    separate, clearly-labelled thing — not a silent redefinition of what
    "the tenant's budget" means here.

    Returns None when the tenant has no allocated_budget configured at all
    (nullable — never had one set), isn't found, or tenant_id isn't a
    plain integer (this consumer never validates the OTel tenantId
    attribute's shape upstream — see handler._get_otel_attributes).
    """
    if not tenant_id.isdigit():
        return None

    rows = (
        await auth_db.execute(
            text(
                "SELECT t.allocated_budget AS allocated_budget,"
                "       t.budget_effective_from AS budget_effective_from,"
                "       t.budget_effective_to AS budget_effective_to, ak.id AS api_key_id"
                "  FROM tenants t"
                "  LEFT JOIN applications a ON a.tenant_id = t.id"
                "  LEFT JOIN api_key ak ON ak.application_id = a.id"
                " WHERE t.id = :tenant_id"
            ),
            {"tenant_id": int(tenant_id)},
        )
    ).all()
    if not rows:
        return None

    allocated_budget = rows[0].allocated_budget
    if allocated_budget is None:
        return None
    effective_from = rows[0].budget_effective_from
    effective_to = rows[0].budget_effective_to

    key_ids = [row.api_key_id for row in rows if row.api_key_id is not None]
    if not key_ids:
        return TenantBudgetStatus(
            used=Decimal("0"), snap=allocated_budget, effective_from=effective_from, effective_to=effective_to,
        )

    used_row = (
        await core_db.execute(
            text(
                "SELECT COALESCE(SUM(api_key_budget_used), 0) AS total"
                "  FROM budget_usage WHERE api_key_id = ANY(:key_ids)"
            ),
            {"key_ids": key_ids},
        )
    ).first()
    used = used_row.total if used_row is not None else Decimal("0")
    return TenantBudgetStatus(used=used, snap=allocated_budget, effective_from=effective_from, effective_to=effective_to)


@dataclass
class BillingWriteResult:
    """Result of the fused budget-deduction + quota-upsert write.

    tier_id is None when the span carried no tier_id (non-API-key request or
    missing header) — quota_upsert produces no row. budget_exhausted is False
    when api_key_id is 0/absent (no budget row to check) or when the key has
    no snap set (NULL ceiling = unlimited).

    quota_recorded=False with tier_id set means no tier_quotas row matches
    this tier/tasktype — quota_exhausted defaults to True ("not entitled"),
    but callers whose pricing.task_type was empty must override it to False.
    """
    api_key_budget_used: Decimal
    api_key_budget_snap: Optional[Decimal]
    tier_id: Optional[str]
    budget_exhausted: bool
    quota_recorded: bool
    quota_exhausted: bool
    quota_used: Optional[Decimal] = None
    quota_snap: Optional[Decimal] = None


async def get_service_pricing(
    db: AsyncSession,
    service_id: str,
) -> Optional[ServicePricing]:
    """Return pricing for service_id; checks Redis cache before hitting DB."""
    try:
        redis = get_redis_client()
    except RuntimeError:
        redis = None
    cache_key = f"{Constants.PRICING_CACHE_PREFIX}{service_id}"

    if redis is not None:
        cached = await redis.hgetall(cache_key)
        if cached:
            return ServicePricing(
                task_type=cached.get("task_type", ""),
                unit_rate=Decimal(cached["unit_rate"]) if cached.get("unit_rate") else None,
                cost_per_unit=Decimal(cached["cost_per_unit"]) if cached.get("cost_per_unit") else None,
                unit_size=int(cached["unit_size"]) if cached.get("unit_size") else None,
                cached_input_cost_per_unit=_decimal_or_none(cached.get("cached_input_cost_per_unit")),
                output_cost_per_unit=_decimal_or_none(cached.get("output_cost_per_unit")),
            )

    result = await db.execute(
        text(
            "SELECT task_type, unit_rate, cost_per_unit, unit_size,"
            " cached_input_cost_per_unit, output_cost_per_unit"
            " FROM mm_services"
            " WHERE service_id = :service_id AND deleted_at IS NULL"
            " ORDER BY created_at DESC"
            " LIMIT 1"
        ),
        {"service_id": service_id},
    )
    row = result.first()
    if row is None:
        return None

    pricing = ServicePricing(
        task_type=row.task_type or "",
        unit_rate=Decimal(str(row.unit_rate)) if row.unit_rate is not None else None,
        cost_per_unit=Decimal(str(row.cost_per_unit)) if row.cost_per_unit is not None else None,
        unit_size=int(row.unit_size) if row.unit_size else None,
        cached_input_cost_per_unit=_decimal_or_none(row.cached_input_cost_per_unit),
        output_cost_per_unit=_decimal_or_none(row.output_cost_per_unit),
    )

    # Only cache when the service has a task_type configured; otherwise
    # a stale empty entry would block billing for 1 hour after admin adds pricing.
    if redis is not None and pricing.task_type:
        pipe = redis.pipeline()
        await pipe.hset(cache_key, mapping={
            "task_type": pricing.task_type,
            "unit_rate": str(pricing.unit_rate) if pricing.unit_rate is not None else "",
            "cost_per_unit": str(pricing.cost_per_unit) if pricing.cost_per_unit is not None else "",
            "unit_size": str(pricing.unit_size) if pricing.unit_size is not None else "",
            "cached_input_cost_per_unit": _str_or_empty(pricing.cached_input_cost_per_unit),
            "output_cost_per_unit": _str_or_empty(pricing.output_cost_per_unit),
        })
        await pipe.expire(cache_key, Constants.PRICING_CACHE_TTL)
        await pipe.execute()

    return pricing


# Process-local memo for the DB-fallback path, keyed by lowercased name.
# Bounded by the size of the catalogue (~12 rows), so no eviction policy needed.
_inference_type_ids: dict[str, tuple[Optional[int], float]] = {}


async def get_inference_type_id(db: AsyncSession, inference_name: str) -> Optional[int]:
    """Resolve inference_type_id for a task type; Redis, then memo, then DB.

    Reads ``core:inference_type:<name>`` — written by platform-core's
    ``inference_type_cache``, a cross-service contract (both services must
    share a Redis host and logical DB). The DB fallback is mandatory, not
    belt-and-braces: these keys live under allkeys-lru pressure, and a
    cache-only path would silently stop resolving ids under memory pressure.

    This function deliberately does **not** write back to Redis. Those keys hold
    the whole catalogue row and platform-core reads them expecting that shape;
    writing a partial ``{"id": n}`` from here would corrupt them. platform-core
    stays the single writer (it warms on startup and rebuilds on every
    mutation). The process-local memo below keeps a cold Redis from costing a
    DB round-trip per message — one per task type per process instead.

    Returns None when the name is empty or absent from the catalogue. From
    phase 2 on, None means **quota cannot be enforced for this span**: the upsert
    joins and conflicts on inference_type_id, so a NULL selects no rows. The
    caller must skip the quota decision entirely and must NOT read the resulting
    quota_recorded=False as exhaustion — that would 429 every tenant on an
    otherwise-working tier. See handler._bill_usage.

    A negative result is memoised far more briefly than a positive one: under
    phase 1 a stale negative cost a NULL column value, but now it costs a window
    of unenforced quota for a type an admin has just created.
    """
    if not inference_name:
        return None
    normalized = inference_name.lower()

    try:
        redis = get_redis_client()
    except RuntimeError:
        redis = None

    cache_key = f"{Constants.INFERENCE_TYPE_CACHE_PREFIX}{normalized}"
    if redis is not None:
        try:
            # The key is a hash written by platform-core; pull only the one
            # field this needs. HGET returns None when either the key or the
            # field is absent, which falls through to the memo/DB below.
            cached_id = await redis.hget(cache_key, "id")
            if cached_id:
                return int(cached_id)
        except Exception as exc:
            logger.warning(
                "Inference type cache read failed for %s: %s", normalized, exc
            )

    memo = _inference_type_ids.get(normalized)
    if memo is not None and time.monotonic() < memo[1]:
        return memo[0]

    result = await db.execute(
        text("SELECT id FROM inference_types WHERE name = :name LIMIT 1"),
        {"name": normalized},
    )
    row = result.first()
    type_id = int(row.id) if row is not None else None
    if type_id is None:
        logger.error(
            "Inference type %r is not in the inference_types catalogue "
            "(checked Redis, process memo and the database) — quota cannot be "
            "enforced for it. Create it via POST /inference-types.",
            normalized,
            extra={"event": "ppu.inference_type.unresolved", "task_type": normalized},
        )
    ttl = (
        Constants.INFERENCE_TYPE_MEMO_TTL
        if type_id is not None
        else Constants.INFERENCE_TYPE_NEGATIVE_MEMO_TTL
    )
    _inference_type_ids[normalized] = (type_id, time.monotonic() + ttl)
    return type_id


def _decimal_or_none(value) -> Optional[Decimal]:
    """A DB Numeric or a cached string ("" = not set) as Decimal, else None.
    0 is a real price and stays 0."""
    if value is None or value == "":
        return None
    return Decimal(str(value))


def _str_or_empty(value: Optional[Decimal]) -> str:
    return str(value) if value is not None else ""


def _per_unit_rate(price: Optional[Decimal], pricing: ServicePricing) -> Optional[Decimal]:
    """₹ per single token for a price quoted per unit_size tokens."""
    if price is None or not pricing.unit_size:
        return None
    return price / pricing.unit_size


def calculate_llm_cost(
    input_tokens: Decimal, cached_input_tokens: Decimal, output_tokens: Decimal, pricing: ServicePricing,
) -> LlmCost:
    """Cost of one LLM request, each token counted in one category only.

    input_tokens is the request's full prompt_tokens; cached_input_tokens is
    the part of it served from the model's prefix cache (0 when the request
    didn't report any), so uncached input = input_tokens - cached. Uncached
    input is priced at the input price (unit_rate, else cost_per_unit /
    unit_size, exactly as calculate_cost), cached input at
    cached_input_cost_per_unit and output at output_cost_per_unit, both per
    unit_size tokens. A missing cached/output price falls back to the input
    price, so a service without them bills exactly as it did before."""
    cached = min(max(cached_input_tokens, Decimal(0)), input_tokens)
    uncached = input_tokens - cached
    input_rate = pricing.unit_rate or _per_unit_rate(pricing.cost_per_unit, pricing) or Decimal(0)
    cached_rate = _per_unit_rate(pricing.cached_input_cost_per_unit, pricing)
    output_rate = _per_unit_rate(pricing.output_cost_per_unit, pricing)
    return LlmCost(
        input_cost=uncached * input_rate,
        cached_input_cost=cached * (input_rate if cached_rate is None else cached_rate),
        output_cost=output_tokens * (input_rate if output_rate is None else output_rate),
    )


def calculate_cost(total_units: Decimal, pricing: ServicePricing) -> Decimal:
    """
    ₹ cost for total_units.
    unit_rate (₹/unit) takes precedence; falls back to cost_per_unit / unit_size.
    Returns 0 when pricing fields are absent.
    """
    if pricing.unit_rate:
        return total_units * pricing.unit_rate
    if pricing.cost_per_unit and pricing.unit_size:
        return (total_units / pricing.unit_size) * pricing.cost_per_unit
    return Decimal(0)


async def deduct_balance_and_update_quota(
    db: AsyncSession,
    tenant_id: str,
    billing_month: str,
    units: Decimal,
    cost: Decimal,
    api_key_id: int = 0,
    tier_id: Optional[str] = None,
    inference_type_id: Optional[int] = None,
) -> BillingWriteResult:
    """
    Single round-trip fusing budget deduction (budget_usage) + quota upsert
    (quota_usage).

    budget_update: plain UPDATE on budget_usage keyed by api_key_id. Produces
    no row when api_key_id=0 or no budget_usage row exists for the key —
    budget tracking is silently skipped (key has no budget ceiling).

    quota_upsert: looks up monthly_quota_snap from tier_quotas using tier_id
    passed directly from the OTel span (set by auth service, propagated via
    X-Tier-ID header → context → span attribute). Produces no row when
    tier_id is None, inference_type_id is None, or tier_quotas has no matching
    (tier_id, inference_type_id) row. CAST(:tier_id AS uuid) with a SQL NULL
    evaluates the WHERE condition to UNKNOWN (never TRUE), so the INSERT selects
    no rows — safe no-op, and the same is true of a NULL inference_type_id.
    Passing an empty string instead of None would raise
    "invalid input syntax for type uuid" in Postgres; callers must normalise
    "" to None before calling (handler._get_otel_attributes does this).

    The join and the ON CONFLICT target are both keyed on inference_type_id
    . Two details that look cosmetic and are not:

      * inference_name is written from ``it.name``, not from a bound parameter.
        The retained legacy column stops being a free-text write, which is what
        keeps the old name-keyed unique constraint and the new id-keyed one
        equivalent while both exist on the table.
      * the inserted id is ``tq.inference_type_id``, not the bound parameter.
        They are equal by the join predicate, but taking it from the joined row
        makes it NOT NULL *by construction*. That is what replaces a NOT NULL
        constraint on quota_usage.inference_type_id — do not "simplify" it back
        to :inference_type_id.

    A caller that cannot resolve inference_type_id must NOT read the resulting
    quota_recorded=False as exhaustion — see handler._bill_usage, which fails
    open on a catalogue gap rather than 429ing every tenant on the tier.
    """
    result = await db.execute(
        text(
            "WITH budget_update AS ("
            "    UPDATE budget_usage"
            "       SET api_key_budget_used = api_key_budget_used + :cost,"
            "           updated_at = now()"
            "     WHERE api_key_id = :api_key_id"
            "    RETURNING api_key_budget_used, api_key_budget_snap"
            "),"
            " quota_upsert AS ("
            "    INSERT INTO quota_usage"
            "      (id, tenant_id, inference_name, inference_type_id, billing_month,"
            "       monthly_quota_snap, monthly_quota_used, tier_id)"
            "    SELECT gen_random_uuid(), :tenant_id, it.name,"
            "           tq.inference_type_id, :billing_month,"
            "           tq.monthly_quota, :units, :tier_id"
            "    FROM tier_quotas tq"
            "    JOIN inference_types it ON it.id = tq.inference_type_id"
            "    WHERE tq.tier_id = CAST(:tier_id AS uuid)"
            "      AND tq.inference_type_id = CAST(:inference_type_id AS int)"
            "    ON CONFLICT (tenant_id, inference_type_id, billing_month, tier_id)"
            "    DO UPDATE SET monthly_quota_used = quota_usage.monthly_quota_used + EXCLUDED.monthly_quota_used,"
            "                  inference_name = EXCLUDED.inference_name,"
            "                  updated_at = now()"
            "    RETURNING monthly_quota_used, monthly_quota_snap, tier_id"
            " )"
            " SELECT budget_update.api_key_budget_used, budget_update.api_key_budget_snap,"
            "        quota_upsert.monthly_quota_used, quota_upsert.monthly_quota_snap,"
            "        quota_upsert.tier_id"
            " FROM (SELECT 1) _dual"
            " LEFT JOIN budget_update ON true"
            " LEFT JOIN quota_upsert ON true"
        ),
        {
            "api_key_id": api_key_id,
            "tenant_id": tenant_id,
            "inference_type_id": inference_type_id,
            "billing_month": billing_month,
            "units": units,
            "cost": cost,
            "tier_id": tier_id,
        },
    )
    row = result.first()

    budget_used = row.api_key_budget_used if row and row.api_key_budget_used is not None else Decimal(0)
    budget_snap = row.api_key_budget_snap if row and row.api_key_budget_snap is not None else None
    tier_id_from_row = str(row.tier_id) if row and row.tier_id is not None else None
    tier_id = tier_id_from_row or tier_id or None

    if tier_id is None:
        logger.warning("deduct_balance: tenant=%s has no active tier — quota upsert skipped", tenant_id)

    budget_exhausted = (
        budget_snap is not None and budget_used >= budget_snap
    )

    quota_recorded = row is not None and row.monthly_quota_used is not None
    quota_exhausted = (not quota_recorded) or (row.monthly_quota_used >= row.monthly_quota_snap)
    quota_used = row.monthly_quota_used if quota_recorded else None
    quota_snap = row.monthly_quota_snap if quota_recorded else None

    return BillingWriteResult(
        api_key_budget_used=budget_used,
        api_key_budget_snap=budget_snap,
        tier_id=tier_id,
        budget_exhausted=budget_exhausted,
        quota_recorded=quota_recorded,
        quota_exhausted=quota_exhausted,
        quota_used=quota_used,
        quota_snap=quota_snap,
    )


@dataclass(frozen=True)
class UsageEvent:
    """One billed span, as written to usage_events (the Usage Dashboard's
    source for Today, and the daily_usage rollup's input). span_id is not
    stored (migration a7c3e9f1b5d2): rows are keyed on (correlation_id,
    occurred_at), and the spans of one request end at different instants.

    total_units is what was billed: LLM input + output tokens (cached input
    is part of input), other task types their input units. The three costs
    are what was charged per category; for non-LLM spans the whole charge is
    input_units_cost. total_cost is generated by Postgres from the three."""
    correlation_id: str
    occurred_at: datetime                 # span end time (UTC): the partition key
    tenant_id: Optional[int]
    application_id: Optional[int]
    api_key_id: Optional[int]
    tier_id: Optional[str]
    service_id: str
    inference_type_id: Optional[int]
    task_type: str
    status_code: Optional[int]
    total_units: Decimal
    cached_input_units: Decimal
    output_units: Decimal
    input_units_cost: Decimal
    cached_input_units_cost: Decimal
    output_units_cost: Decimal
    # Request rows only (from the "request" span): the request was sent to a
    # fallback service, and its duration in milliseconds.
    sent_to_fallback: bool = False
    response_time_ms: Optional[int] = None
    # usage_events.metadata: the agent run (and tool) a row belongs to.
    metadata: Optional[dict] = None


# tier_id and service_id are foreign keys, but the span carries them as sent:
# a tier deleted since (or a service soft-deleted mid-flight) must not fail
# the insert, so each is resolved by subquery and lands NULL when it no longer
# exists. unit_of_measurement comes from the catalogue row for the type.
# ON CONFLICT on the primary key (correlation_id, occurred_at): a Kafka
# redelivery of a span already recorded (same correlation id, same end time)
# writes nothing.
_INSERT_USAGE_EVENT = text(
    "INSERT INTO usage_events"
    "  (correlation_id, occurred_at, tenant_id, application_id, api_key_id,"
    "   tier_id, service_id, inference_type_id, task_type, unit_of_measurement, status_code,"
    "   total_units, cached_input_units, output_units,"
    "   input_units_cost, cached_input_units_cost, output_units_cost,"
    "   sent_to_fallback, response_time_ms, metadata)"
    " VALUES"
    "  (:correlation_id, :occurred_at, :tenant_id, :application_id, :api_key_id,"
    "   (SELECT id FROM tiers WHERE id = CAST(:tier_id AS uuid)),"
    "   (SELECT service_id FROM mm_services WHERE service_id = :service_id),"
    "   CAST(:inference_type_id AS int), :task_type,"
    "   (SELECT unit FROM inference_types WHERE id = CAST(:inference_type_id AS int)),"
    "   :status_code,"
    "   :total_units, :cached_input_units, :output_units,"
    "   :input_units_cost, :cached_input_units_cost, :output_units_cost,"
    "   :sent_to_fallback, :response_time_ms, CAST(:metadata AS jsonb))"
    " ON CONFLICT (correlation_id, occurred_at) DO NOTHING"
)


async def record_usage_event(db: AsyncSession, event: UsageEvent) -> bool:
    """Write one usage_events row in the caller's billing transaction, so it
    commits together with the budget deduction and quota upsert, or not at
    all. Runs inside a SAVEPOINT and never raises: the dashboard row is a
    record of the charge, so a failed insert is logged and rolled back to the
    savepoint, and the billing itself still commits. Returns whether the
    insert ran (a conflict on the key counts as ran).

    A conflict writes no row, and under (correlation_id, occurred_at) it isn't
    always a redelivery: RequestMiddleware takes a client-sent
    X-Correlation-ID as is, so two requests sharing one that end in the same
    microsecond collide, and the second is charged with no row. Redeliveries
    are normally stopped earlier by the Redis dedup check, so a conflict is
    logged as a warning to keep a dropped row visible."""
    try:
        async with db.begin_nested():
            result = await db.execute(_INSERT_USAGE_EVENT, {
                "correlation_id": event.correlation_id,
                "occurred_at": event.occurred_at,
                "tenant_id": event.tenant_id,
                "application_id": event.application_id,
                "api_key_id": event.api_key_id,
                "tier_id": event.tier_id,
                "service_id": event.service_id,
                "inference_type_id": event.inference_type_id,
                "task_type": event.task_type,
                "status_code": event.status_code,
                "total_units": event.total_units,
                "cached_input_units": event.cached_input_units,
                "output_units": event.output_units,
                "input_units_cost": event.input_units_cost,
                "cached_input_units_cost": event.cached_input_units_cost,
                "output_units_cost": event.output_units_cost,
                "sent_to_fallback": event.sent_to_fallback,
                "response_time_ms": event.response_time_ms,
                "metadata": json.dumps(event.metadata) if event.metadata else None,
            })
        if result.rowcount == 0:
            logger.warning(
                "usage_events row already exists for this key — no row written for this span"
                " (a redelivery that got past the Redis dedup check, or another span with the"
                " same correlation_id ending in the same microsecond; billing still committed)"
                " | correlation_id=%s occurred_at=%s tenant=%s service=%s total_cost=%s",
                event.correlation_id, event.occurred_at.isoformat(), event.tenant_id,
                event.service_id,
                event.input_units_cost + event.cached_input_units_cost + event.output_units_cost,
                extra={"event": "ppu.usage_event.key_conflict"},
            )
        return True
    except Exception as exc:
        logger.error(
            "usage_events insert failed — billing still committed, dashboard row missing"
            " | correlation_id=%s occurred_at=%s: %s",
            event.correlation_id, event.occurred_at.isoformat(), exc,
            extra={"event": "ppu.usage_event.insert_failed"},
        )
        return False


AI_INFERENCE_SPAN = "ai-inference"
REQUEST_SPAN = "request"
# One per billable agent tool call, written by harness-service's tool gateway.
TOOL_CALL_SPAN = "tool-call"
TOOL_CALL_TYPE = "tool_call"


def _get_billing_data(message: Message) -> Optional[dict]:
    payload_bytes = message.value()
    logger.debug(
        "Message received | topic=%s partition=%d offset=%d size=%d bytes",
        message.topic(),
        message.partition(),
        message.offset(),
        len(payload_bytes) if payload_bytes else 0,
    )

    if not payload_bytes:
        logger.warning("Empty message payload — skipping offset=%d", message.offset())
        return None

    try:
        data = json.loads(payload_bytes)
    except json.JSONDecodeError as exc:
        logger.error("Failed to parse Kafka message as JSON: %s", exc)
        return None

    # ai-inference spans and tool-call records are billed; request spans give
    # each request its usage_events row (see handler._record_request). model
    # spans aren't used.
    span_name = data.get("name", "")
    if span_name not in (AI_INFERENCE_SPAN, REQUEST_SPAN, TOOL_CALL_SPAN):
        logger.debug("Skipping span | span_name=%r offset=%d", span_name, message.offset())
        return None

    return data


def _get_billed_key(correlation_id: str, span_id: str) -> str:
    return f"{Constants.BILLED_KEY_PREFIX}{correlation_id}:{span_id}" if correlation_id else ""


async def _update_billing_on_cache(is_already_billed: bool, billed_key: str, correlation_id: str) -> None:
    # Do not change the following strict check of False to not(is_already_billed)
    # noinspection PySimplifyBooleanCheck
    if is_already_billed is False:
        try:
            redis = get_redis_client()
            await redis.set(billed_key, "1", ex=Constants.BILLED_KEY_TTL)
        except Exception as exc:
            logger.warning(
                "Failed to set Redis dedup key for correlation_id=%s: %s",
                correlation_id, exc,
            )
