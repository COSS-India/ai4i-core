"""AI4IDS-3903: a ledger row means the event was handed to Kafka.

Recipients are resolved before the claim. An occurrence nobody would
receive (e.g. a tenant with no active Tenant Admin, with the Adopter Admin
copy off) is a NO_RECIPIENTS failure row and is not claimed, so a later run
sends it once someone is assigned. A claim whose publish failed is released,
so the next run claims it again. Covers emit_state_bulk (the key-expiry job),
emit_state and emit_band_batch."""

from contextlib import asynccontextmanager
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from ai4i_core.kafka import pipeline
from ai4i_core.kafka.cache import CacheRead
from ai4i_core.kafka.constants import (
    FailureCode,
    NotificationModule,
    NotificationName,
    NotificationScope,
    NotificationType,
    Operation,
    Severity,
    ThresholdUnit,
)
from ai4i_core.kafka.keys import monitoring_subject, utc_now
from ai4i_core.kafka.models import (
    NO_LEDGER_ROW,
    Band,
    LedgerState,
    Measurement,
    Recipient,
    SettingsRow,
    SettingsSnapshot,
    TenantSubscriptions,
)
from ai4i_core.kafka.pipeline import BandItem, StateItem, emit_band_batch, emit_state, emit_state_bulk

GRACE = NotificationName.GRACE_PERIOD_EXPIRING
QUOTA_UPDATED = NotificationName.QUOTA_LIMIT_UPDATED
TENANT_ADMIN = Recipient("ta7@x.io", "Institution Admin")
ADOPTER_ADMIN = Recipient("admin@x.io", "Adopter Admin")


def _state_row(name, admin: bool, row_id: int = 31) -> SettingsRow:
    return SettingsRow(
        id=row_id, name=name, type=NotificationType.NOTIFICATION, module=NotificationModule.API_KEY,
        scope=NotificationScope.GLOBAL, channels=("EMAIL",),
        recipient_roles={"ADMIN": admin, "TENANT ADMIN": True}, bands=(),
    )


@asynccontextmanager
async def _session():
    yield SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())


def _failure_codes(rt):
    return [call.args[1] for call in rt.failures.record.await_args_list]


@pytest.fixture
def rt(monkeypatch):
    """Tenant 7 has an Institution Admin; tenant 1 has none. Every claim
    wins; claims and releases are recorded."""
    runtime = MagicMock()
    runtime.failures.record = AsyncMock()
    runtime.core_session_factory = _session
    runtime.auth_session_factory = _session
    runtime.publisher.send = AsyncMock(return_value=True)
    runtime.cache.write_ledger = AsyncMock()
    runtime.claimed = []
    runtime.released = []
    runtime.row = _state_row(GRACE, admin=False)

    async def read(*, tenant_ids=(), context_name=None, ledger_refs=()):
        return CacheRead(
            settings=SettingsSnapshot(built_at="2026-12-09T00:00:00.000Z", rows={runtime.row.name.value: runtime.row}),
            subscriptions={t: TenantSubscriptions(tenant_id=t, built_at="2026-12-09T00:00:00.000Z") for t in tenant_ids},
        )

    async def claim_state_bulk(session, notification_id, claims):
        runtime.claimed.extend(claims)
        return list(claims)

    async def claim_state(session, notification_id, tenant_id, subject, state_hash, event_id):
        runtime.claimed.append((tenant_id, subject, event_id))
        return True

    async def release_claims(session, notification_id, claims):
        runtime.released.extend(claims)
        return len(claims)

    def _tenant_admins(tenant_id):
        return [TENANT_ADMIN] if str(tenant_id) == "7" else []

    async def for_tenants(session, tenant_ids, recipient_roles, extra_user_ids):
        admins = [ADOPTER_ADMIN] if recipient_roles.get("ADMIN") else []
        return {t: _tenant_admins(t) for t in tenant_ids}, admins

    async def for_tenant(session, tenant_id, recipient_roles, extra_user_ids=()):
        recipients = _tenant_admins(tenant_id)
        if recipient_roles.get("ADMIN"):
            recipients = recipients + [ADOPTER_ADMIN]
        return recipients, f"Institution {tenant_id}"

    runtime.cache.read = read
    runtime.recipients.for_tenants = for_tenants
    runtime.recipients.for_tenant = for_tenant
    monkeypatch.setattr(pipeline, "get_runtime", lambda: runtime)
    monkeypatch.setattr(pipeline, "claim_state_bulk", claim_state_bulk)
    monkeypatch.setattr(pipeline, "claim_state", claim_state)
    monkeypatch.setattr(pipeline, "release_claims", release_claims)
    return runtime


def _grace_item(tenant_id: str, key_id: str = "6065", days_before: int = 10) -> StateItem:
    return StateItem(
        tenant_id=tenant_id,
        subject={
            "api_key_id": key_id, "rotated_at": "2026-12-05T10:30:00Z",
            "expires_at": "2026-12-19T10:30:00Z", "days_before": str(days_before),
        },
        new_state={"days_before": days_before},
        details=["Billing App", "ab12******gh78", "19 Dec 2026", days_before, "cd34******ij90"],
        tenant_name=f"Institution {tenant_id}",
        severity=Severity.INFO,
    )


# ── emit_state_bulk (key-expiry job) ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_tenant_without_institution_admin_is_not_claimed(rt):
    """The reported case: tenant 1 has no Institution Admin and the Adopter
    Admin copy is off. No ledger row, a NO_RECIPIENTS failure row, no
    email; tenant 7 in the same page is sent as before."""
    sent = await emit_state_bulk(GRACE, [_grace_item("1"), _grace_item("7", key_id="7001")])

    assert [claim.tenant_id for claim in rt.claimed] == ["7"]
    envelopes = [call.args[0] for call in rt.publisher.send.await_args_list]
    assert [e.tenant_id for e in envelopes] == ["7"]
    assert len(sent) == 1
    assert _failure_codes(rt) == [FailureCode.NO_RECIPIENTS]
    assert rt.failures.record.await_args.kwargs["tenant_id"] == "1"
    assert rt.released == []


@pytest.mark.asyncio
async def test_tenant_without_institution_admin_is_sent_to_the_adopter_admin_when_checked(rt):
    rt.row = _state_row(GRACE, admin=True)

    await emit_state_bulk(GRACE, [_grace_item("1")])

    (envelope,) = [call.args[0] for call in rt.publisher.send.await_args_list]
    assert envelope.recipients == [ADOPTER_ADMIN]
    assert [claim.tenant_id for claim in rt.claimed] == ["1"]
    assert FailureCode.NO_RECIPIENTS not in _failure_codes(rt)


@pytest.mark.asyncio
async def test_failed_publish_releases_the_claim(rt):
    rt.publisher.send = AsyncMock(return_value=False)

    sent = await emit_state_bulk(GRACE, [_grace_item("7")])

    assert sent == []
    (claim,) = rt.claimed
    assert rt.released == [(claim.tenant_id, claim.subject, claim.event_id)]


@pytest.mark.asyncio
async def test_recipient_lookup_failure_claims_nothing(rt):
    async def broken(*args, **kwargs):
        raise RuntimeError("auth db down")

    rt.recipients.for_tenants = broken

    assert await emit_state_bulk(GRACE, [_grace_item("7")]) == []
    assert rt.claimed == []
    assert _failure_codes(rt) == [FailureCode.RECIPIENTS_LOOKUP_FAILED]


@pytest.mark.asyncio
async def test_consolidated_admin_copy_keeps_the_claim_of_a_tenant_without_its_own_recipient(rt):
    """QUOTA_LIMIT_UPDATED: tenant 1 has no Institution Admin, but the
    consolidated Adopter Admin copy names it, so its claim stays."""
    rt.row = _state_row(QUOTA_UPDATED, admin=True, row_id=21)
    item = StateItem(
        tenant_id="1", tenant_name="Institution 1", subject={"model_task_type": "asr"},
        new_state={"to_quota": "20000"}, details=["Master Tier", ["ASR: changed to 20000"], "2026-11-01"],
    )

    await emit_state_bulk(QUOTA_UPDATED, [item])

    assert [claim.tenant_id for claim in rt.claimed] == ["1"]
    assert rt.released == []
    envelopes = [call.args[0] for call in rt.publisher.send.await_args_list]
    assert [e.recipients for e in envelopes] == [[ADOPTER_ADMIN]]


# ── emit_state ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_emit_state_without_recipients_is_not_claimed(rt):
    item = _grace_item("1")

    assert await emit_state(GRACE, "1", item.new_state, subject=item.subject, details=item.details) is None
    assert rt.claimed == []
    assert _failure_codes(rt) == [FailureCode.NO_RECIPIENTS]
    rt.publisher.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_emit_state_failed_publish_releases_the_claim(rt):
    rt.publisher.send = AsyncMock(return_value=False)
    item = _grace_item("7")

    assert await emit_state(GRACE, "7", item.new_state, subject=item.subject, details=item.details) is None
    ((tenant_id, subject, event_id),) = rt.claimed
    assert rt.released == [(tenant_id, subject, event_id)]


# ── emit_band_batch ──────────────────────────────────────────────────────────

WARN = Band(Decimal("5"), ThresholdUnit.PERCENT, Severity.WARNING)


@pytest.fixture
def band_rt(rt, monkeypatch):
    row = SettingsRow(
        id=11, name=NotificationName.ERROR_RATE_5XX, type=NotificationType.MONITORING,
        module=NotificationModule.MONITORING, scope=NotificationScope.GLOBAL, channels=("EMAIL",),
        recipient_roles={"ADMIN": True}, bands=(WARN,),
    )
    snapshot = SettingsSnapshot(built_at="2026-12-09T00:00:00.000Z", rows={row.name.value: row})
    rt.config.notif_monitor_cooldown_s = 1800
    rt.cache.peek_settings.return_value = snapshot
    rt.recipients.for_roles = AsyncMock(return_value=[ADOPTER_ADMIN])
    rt.band_claims = []

    async def read(*, tenant_ids=(), ledger_refs=(), context_name=None):
        return CacheRead(settings=snapshot, ledger={ref.key: NO_LEDGER_ROW for ref in ledger_refs})

    async def claim_band(session, notification_id, ref, band_value, event_id):
        rt.band_claims.append(ref.key)
        return LedgerState(True, band_value, True, utc_now())

    rt.cache.read = read
    monkeypatch.setattr(pipeline, "claim_band", claim_band)
    monkeypatch.setattr(pipeline, "reread", AsyncMock(return_value=NO_LEDGER_ROW))
    return rt


def _band_item(service="asr-service", value="9.1"):
    return BandItem(
        name=NotificationName.ERROR_RATE_5XX, tenant_id=None, subject=monitoring_subject(service),
        observed=Measurement(Decimal(value), ThresholdUnit.PERCENT), fallback_details=["x"],
    )


@pytest.mark.asyncio
async def test_band_without_recipients_is_not_claimed(band_rt):
    band_rt.recipients.for_roles = AsyncMock(return_value=[])

    assert await emit_band_batch([_band_item()]) == []
    assert band_rt.band_claims == []
    assert _failure_codes(band_rt) == [FailureCode.NO_RECIPIENTS]
    band_rt.cache.write_ledger.assert_not_awaited()


@pytest.mark.asyncio
async def test_band_failed_publish_releases_the_claim_and_clears_the_cache(band_rt):
    band_rt.publisher.send = AsyncMock(return_value=False)

    assert await emit_band_batch([_band_item()]) == []
    (key,) = band_rt.band_claims
    assert len(band_rt.released) == 1
    # The second write_ledger marks the released key absent, so the next
    # evaluation fires it again instead of reading it as triggered.
    last = band_rt.cache.write_ledger.await_args_list[-1]
    assert last.args[0] == {key: NO_LEDGER_ROW}


@pytest.mark.asyncio
async def test_band_release_failure_is_recorded(band_rt, monkeypatch):
    band_rt.publisher.send = AsyncMock(return_value=False)

    async def broken(*args, **kwargs):
        raise RuntimeError("core db down")

    monkeypatch.setattr(pipeline, "release_claims", broken)

    await emit_band_batch([_band_item()])

    (call,) = [c for c in band_rt.failures.record.await_args_list if c.kwargs.get("operation") is Operation.LEDGER_RELEASE]
    assert call.args[1] is FailureCode.LEDGER_WRITE_FAILED
