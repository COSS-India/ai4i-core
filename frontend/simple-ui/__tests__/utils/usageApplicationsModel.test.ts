import {
  API_KEY_SORT_ACCESSORS,
  apiKeyBudgetStatus,
  applicationTag,
  buildActivityChartData,
  apiKeyLifecycle,
  filterApiKeys,
  formatMaskedKey,
  hasOnlyFailedRequests,
  isPartialBucket,
  kpiTrend,
  nonCurrentKeys,
  performanceApiKeys,
  resolveGraphStep,
} from '../../src/utils/usageApplicationsModel';
import type { ApiKeyUsageItem, ApplicationRequests } from '../../src/types/applicationUsage';
import type { MeteringGraph, MeteringPeriodEcho } from '../../src/types/metering';

const DAY = 86_400;
// 1 Nov 2026 00:00 IST = 31 Oct 2026 18:30 UTC.
const NOV_1_IST = Date.UTC(2026, 9, 31, 18, 30) / 1000;

const period = (fromDay: string, toDay: string, startSec: number, endSec: number): MeteringPeriodEcho => ({
  key: 'custom',
  from: fromDay,
  to: toDay,
  start: new Date(startSec * 1000).toISOString(),
  end: new Date(endSec * 1000).toISOString(),
  timezone: 'Asia/Kolkata',
});

const requests = (count: number, successful: number, createdAfterPeriod = false): ApplicationRequests => ({
  requests: { count, percentage: 0 },
  successful: { count: successful, percentage: 0 },
  failed: { count: count - successful, percentage: 0 },
  fallback: { count: 0, rate: 0 },
  createdAfterPeriod,
});

const money = (amount: number, percentage = 0) => ({ amount, percentage });

const key = (over: Partial<ApiKeyUsageItem> & { keyId: number; keyName: string }): ApiKeyUsageItem => ({
  // The API sends the key's last 4 characters.
  maskedKey: `c6${over.keyId}f`.padStart(4, '0'),
  isActive: true,
  isCurrent: true,
  requests: { count: 0, percentage: 0 },
  successful: { count: 0, percentage: 0 },
  failed: { count: 0, percentage: 0 },
  budgetStatus: 'NO_BUDGET',
  allocatedBudget: money(0),
  spendBudget: money(0),
  remainingBudget: money(0),
  periodSpend: money(0),
  ...over,
});

describe('isPartialBucket', () => {
  const end = new Date((NOV_1_IST + 30 * DAY) * 1000).toISOString();
  const later = (NOV_1_IST + 60 * DAY) * 1000;

  it('flags a weekly bar that runs past the period end', () => {
    // Last 30 Days in weeks: the fifth bar starts on day 28 and the period ends on day 30.
    expect(isPartialBucket(NOV_1_IST + 28 * DAY, '1w', end, later)).toBe(true);
  });

  it('keeps a whole bar inside the period', () => {
    expect(isPartialBucket(NOV_1_IST + 21 * DAY, '1w', end, later)).toBe(false);
  });

  it('flags the bar still in progress', () => {
    const now = (NOV_1_IST + 3600 + 600) * 1000; // 01:10 IST
    expect(isPartialBucket(NOV_1_IST + 3600, '1h', null, now)).toBe(true);
    expect(isPartialBucket(NOV_1_IST, '1h', null, now)).toBe(false);
  });
});

describe('resolveGraphStep', () => {
  it("uses the API's step", () => {
    expect(resolveGraphStep({ step: '1w', series: [] }, null)).toBe('1w');
  });

  it('falls back to the period length: hourly for one day, daily up to 31 days, weekly beyond', () => {
    expect(resolveGraphStep(null, period('2026-11-01', '2026-11-01', NOV_1_IST, NOV_1_IST + DAY))).toBe('1h');
    expect(resolveGraphStep(null, period('2026-11-01', '2026-11-30', NOV_1_IST, NOV_1_IST + 30 * DAY))).toBe('1d');
    expect(resolveGraphStep(null, period('2026-10-01', '2026-11-30', NOV_1_IST - 31 * DAY, NOV_1_IST + 30 * DAY))).toBe('1w');
  });
});

describe('buildActivityChartData', () => {
  const graph: MeteringGraph = {
    step: '1d',
    series: [
      { key: 'applications', label: 'Applications', points: [{ ts: NOV_1_IST, value: 3 }, { ts: NOV_1_IST + DAY, value: 1.4 }] },
      { key: 'api_keys', label: 'API Keys', points: [{ ts: NOV_1_IST, value: 7 }, { ts: NOV_1_IST + DAY, value: 2 }] },
    ],
  };
  const twoDays = period('2026-11-01', '2026-11-02', NOV_1_IST, NOV_1_IST + 2 * DAY);
  const afterPeriod = (NOV_1_IST + 10 * DAY) * 1000;

  it('reads the requested series, with IST labels', () => {
    const data = buildActivityChartData(graph, 'applications', twoDays, afterPeriod);
    expect(data.map((p) => p.value)).toEqual([3, 1]);
    expect(data[0].label).toBe('1 Nov');
    expect(data[0].title).toBe('Sun, 1 Nov 2026');
    expect(data.every((p) => !p.partial)).toBe(true);
  });

  it('labels a weekly bar with its days, ending at the period end', () => {
    const weekly: MeteringGraph = {
      step: '1w',
      series: [{ key: 'applications', label: 'Applications', points: [{ ts: NOV_1_IST + 28 * DAY, value: 2 }] }],
    };
    const thirtyDays = period('2026-11-01', '2026-11-30', NOV_1_IST, NOV_1_IST + 30 * DAY);
    const [bar] = buildActivityChartData(weekly, 'applications', thirtyDays, afterPeriod + 30 * DAY * 1000);
    expect(bar.title).toBe('29 Nov – 30 Nov 2026');
    expect(bar.partial).toBe(true);
  });

  it('is empty without the series', () => {
    expect(buildActivityChartData(null, 'applications', twoDays)).toEqual([]);
    expect(buildActivityChartData({ series: [] }, 'applications', twoDays)).toEqual([]);
  });
});

describe('application rows', () => {
  it('flags an application whose every request failed', () => {
    expect(hasOnlyFailedRequests(requests(4, 0))).toBe(true);
    expect(hasOnlyFailedRequests(requests(4, 1))).toBe(false);
    expect(hasOnlyFailedRequests(requests(0, 0))).toBe(false);
  });

  it('tags created-after-period before only-failed', () => {
    expect(applicationTag(requests(0, 0, true))).toBe('Created after period');
    expect(applicationTag(requests(2, 0))).toBe('Only failed requests');
    expect(applicationTag(requests(2, 2))).toBeNull();
  });
});

describe('kpiTrend', () => {
  const kpis = [
    { key: 'total_requests', label: 'Total Requests', value: '1,200', previous: '1,000', pct_change: 20 },
    { key: 'successful', label: 'Successful', value: 5, previous: null, pct_change: null },
  ];

  it('gives the previous value and the change', () => {
    expect(kpiTrend(kpis, 'total_requests')).toEqual({ pctChange: 20, previous: 'Prev 1,000' });
  });

  it('shows nothing without a previous value or the KPI', () => {
    expect(kpiTrend(kpis, 'successful')).toEqual({ pctChange: null, previous: null });
    expect(kpiTrend(kpis, 'fallback_requests')).toEqual({ pctChange: null, previous: null });
    expect(kpiTrend(undefined, 'total_requests')).toEqual({ pctChange: null, previous: null });
  });
});

describe('API Keys', () => {
  const prod = key({
    keyId: 1,
    keyName: 'Production Key',
    requests: { count: 10, percentage: 80 },
    successful: { count: 9, percentage: 90 },
    budgetStatus: 'NEARING_EXHAUSTION',
    allocatedBudget: money(1000),
    spendBudget: money(850, 85),
  });
  const test = key({ keyId: 2, keyName: 'Testing Key', budgetStatus: 'WITHIN_LIMIT', allocatedBudget: money(500), spendBudget: money(50, 10) });
  const old = key({ keyId: 3, keyName: 'Old Key', isCurrent: false });

  const revokedUsed = key({ keyId: 4, keyName: 'Revoked Key', isActive: false, isCurrent: false, requests: { count: 20, percentage: 100 } });
  const expiredSpent = key({ keyId: 5, keyName: 'Expired Key', isCurrent: false, periodSpend: money(12) });
  const revokedIdle = key({ keyId: 6, keyName: 'Revoked Idle', isActive: false, isCurrent: false });

  it('tells revoked from expired, revoked first', () => {
    expect(apiKeyLifecycle(prod)).toBe('current');
    expect(apiKeyLifecycle(old)).toBe('expired');
    expect(apiKeyLifecycle(revokedUsed)).toBe('revoked');
    expect(apiKeyLifecycle({ isActive: false })).toBe('revoked');
    expect(apiKeyLifecycle({ isActive: true })).toBe('current');
  });

  it('lists current keys, and revoked or expired keys with requests or spend in the period', () => {
    expect(performanceApiKeys([prod, test, old, revokedUsed, expiredSpent, revokedIdle]).map((k) => k.keyId)).toEqual([1, 2, 4, 5]);
    expect(performanceApiKeys([revokedUsed]).map((k) => k.keyId)).toEqual([4]);
    expect(performanceApiKeys(undefined)).toEqual([]);
  });

  it('counts the listed revoked or expired keys', () => {
    expect(nonCurrentKeys([prod, test])).toBeNull();
    expect(nonCurrentKeys([prod, revokedUsed])).toEqual({ count: 1, kind: 'revoked' });
    expect(nonCurrentKeys([expiredSpent])).toEqual({ count: 1, kind: 'expired' });
    expect(nonCurrentKeys([revokedUsed, expiredSpent])).toEqual({ count: 2, kind: 'mixed' });
  });

  it("maps the API's budget status to the Budget tab's", () => {
    expect(apiKeyBudgetStatus(prod)).toBe('nearing');
    expect(apiKeyBudgetStatus(test)).toBe('within');
    expect(apiKeyBudgetStatus(old)).toBe('none');
  });

  it('filters by name or masked key, request activity and budget status', () => {
    const keys = [prod, test];
    const none = { search: '', activity: 'all' as const, status: null };
    expect(filterApiKeys(keys, { ...none, search: 'prod' }).map((k) => k.keyId)).toEqual([1]);
    expect(filterApiKeys(keys, { ...none, search: '2f' }).map((k) => k.keyId)).toEqual([2]);
    expect(filterApiKeys(keys, { ...none, search: 'ak_••••c62f' }).map((k) => k.keyId)).toEqual([2]);
    expect(filterApiKeys(keys, { ...none, activity: 'with' }).map((k) => k.keyId)).toEqual([1]);
    expect(filterApiKeys(keys, { ...none, activity: 'without' }).map((k) => k.keyId)).toEqual([2]);
    expect(filterApiKeys(keys, { ...none, status: 'within' }).map((k) => k.keyId)).toEqual([2]);
  });

  it('shows the last 4 characters after ak_••••', () => {
    expect(formatMaskedKey('945d')).toBe('ak_••••945d');
    expect(formatMaskedKey(' 945d ')).toBe('ak_••••945d');
    expect(formatMaskedKey('')).toBe('—');
    expect(formatMaskedKey(null)).toBe('—');
  });

  it('sorts keys without requests or a budget last', () => {
    expect(API_KEY_SORT_ACCESSORS.health(test)).toBe(-1);
    expect(API_KEY_SORT_ACCESSORS.health(prod)).toBe(90);
    expect(API_KEY_SORT_ACCESSORS.budget(old)).toBe(-1);
    expect(API_KEY_SORT_ACCESSORS.budget(prod)).toBe(85);
  });
});
