import {
  buildInstitutionQuota,
  currentBillingMonth,
  filterEnabledQuotaItems,
  formatAvgRps,
  formatBillingMonthLong,
  formatQuotaPercents,
  formatQuotaResetDate,
  joinNames,
  kpiCount,
  outcomeRateHelpers,
  outcomeShares,
  quotaRemaining,
  quotaStatus,
  splitRequestsServed,
} from '../../src/utils/usageOverview';
import type { MeteringCell } from '../../src/types/metering';

const cell = (key: string, value: string | number, count?: number): MeteringCell => ({ key, label: key, value, count });

describe('kpiCount', () => {
  it('prefers the exact count over the compact value', () => {
    expect(kpiCount(cell('total_requests', '1.2K', 1234))).toBe(1234);
  });
  it('uses a plain value, which is exact', () => {
    expect(kpiCount(cell('total_requests', '75'))).toBe(75);
    expect(kpiCount(cell('total_requests', 0))).toBe(0);
  });
  it("is null for a compact value without a count: it's rounded", () => {
    expect(kpiCount(cell('total_requests', '1.5K'))).toBeNull();
    expect(kpiCount(cell('total_requests', '1.25M'))).toBeNull();
  });
  it('is null when the KPI is absent', () => {
    expect(kpiCount(undefined)).toBeNull();
  });
});

describe('splitRequestsServed', () => {
  const kpis = [
    cell('total_requests', '100', 100),
    cell('successful', '90', 90),
    cell('failed', '10', 10),
    cell('fallback_requests', '12', 12),
    cell('fallback_successful', '8', 8),
    cell('fallback_failed', '4', 4),
  ];

  it('splits each outcome into primary model and after fallback', () => {
    expect(splitRequestsServed(kpis)).toEqual({
      successful: { total: 90, primary: 82, afterFallback: 8 },
      failed: { total: 10, primary: 6, afterFallback: 4 },
    });
  });

  it('each row adds up to its KPI and After fallback adds up to Fallback Requests', () => {
    const s = splitRequestsServed(kpis)!;
    expect(s.successful.primary + s.successful.afterFallback).toBe(90);
    expect(s.failed.primary + s.failed.afterFallback).toBe(10);
    expect(s.successful.afterFallback + s.failed.afterFallback).toBe(12);
  });

  it('is null without the fallback outcomes', () => {
    expect(splitRequestsServed(kpis.slice(0, 3))).toBeNull();
  });

  it('is null when a count is compact without an exact count', () => {
    const compact = [...kpis.slice(0, 1), cell('successful', '1.2K'), ...kpis.slice(2)];
    expect(splitRequestsServed(compact)).toBeNull();
  });
});

describe('outcomeShares', () => {
  const withHelper = (c: MeteringCell, helper: string): MeteringCell => ({ ...c, helper });

  it("uses the API's rates when the counts are compact (1,180 of 1,234 succeeded)", () => {
    // The API sends "1.2K" for both 1,234 and 1,180; parsing them would read 100.0% / 4.5%.
    const kpis = [
      cell('total_requests', '1.2K'),
      withHelper(cell('successful', '1.2K'), '95.62% success rate'),
      withHelper(cell('failed', '54'), '4.38% failure rate'),
      cell('fallback_requests', '1.1K'),
    ];
    expect(outcomeShares(kpis)).toEqual({ successful: 95.6, failed: 4.4, fallback: null });
  });

  it('adds Successful and Failed up to 100.0%', () => {
    const kpis = [
      cell('total_requests', '2K'),
      withHelper(cell('successful', '1.9K'), '95.65% success rate'),
      withHelper(cell('failed', '87'), '4.35% failure rate'),
    ];
    const s = outcomeShares(kpis);
    expect([s.successful, s.failed]).toEqual([95.7, 4.3]);
    expect((s.successful! * 10 + s.failed! * 10) / 10).toBe(100);
  });

  it('works Fallback out from exact counts', () => {
    const kpis = [
      cell('total_requests', '1.2K', 1234),
      withHelper(cell('successful', '1.2K', 1180), '95.62% success rate'),
      withHelper(cell('failed', '54', 54), '4.38% failure rate'),
      cell('fallback_requests', '62', 62),
    ];
    expect(outcomeShares(kpis).fallback).toBeCloseTo((62 / 1234) * 100, 10);
  });

  it('falls back to exact counts without the API rates', () => {
    expect(outcomeShares([cell('total_requests', '200'), cell('successful', '150'), cell('failed', '50')]))
      .toEqual({ successful: 75, failed: 25, fallback: null });
  });

  it('shows no shares without traffic', () => {
    const kpis = [cell('total_requests', '0'), withHelper(cell('successful', '0'), '0.00% success rate'), cell('failed', '0')];
    expect(outcomeShares(kpis)).toEqual({ successful: null, failed: null, fallback: null });
  });
});

describe('formatAvgRps', () => {
  it.each([
    [0, '0'],
    [0.001, '<0.01'],
    [0.0099, '<0.01'],
    [0.01, '0.01'],
    [2.5, '2.50'],
    [null, '—'],
  ])('%p → %p', (value, expected) => {
    expect(formatAvgRps(value as number | null)).toBe(expected);
  });
});

describe('quotaStatus', () => {
  it('uses the API percentage for the thresholds', () => {
    expect(quotaStatus({ quota: 100, used: 10, percentageUsed: 85 }, 80)).toBe('nearing');
  });

  it.each([
    [0, 'unused'],
    [1, 'within'],
    [79.99, 'within'],
    [80, 'nearing'],
    [99.99, 'nearing'],
    [100, 'exhausted'],
    [150, 'exhausted'],
  ])('%p%% used → %p', (used, expected) => {
    expect(quotaStatus({ quota: 100, used }, 80)).toBe(expected);
  });

  it("decides Exhausted from used >= quota, not the API's rounded percentage", () => {
    // 99.996 of 100: the API rounds percentageUsed to 100.0, but 0.004 units are left.
    const almost = { quota: 100, used: 99.996, remaining: 0.004, percentageUsed: 100, percentageRemaining: 0 };
    expect(quotaStatus(almost, 80)).toBe('nearing');
    expect(formatQuotaPercents(almost)).toEqual({ used: '99.9%', remaining: '0.1%' });
    expect(quotaStatus({ quota: 100, used: 100, remaining: 0, percentageUsed: 100, percentageRemaining: 0 }, 80)).toBe('exhausted');
  });

  it('treats any use of a 0 quota as exhausted', () => {
    expect(quotaStatus({ quota: 0, used: 1 }, 80)).toBe('exhausted');
    expect(quotaStatus({ quota: 0, used: 0 }, 80)).toBe('unused');
  });
});

describe('formatQuotaPercents', () => {
  const sum = (p: { used: string; remaining: string }) => parseFloat(p.used) + parseFloat(p.remaining);

  it.each([
    [0, '0.0%', '100.0%'],
    [303, '0.3%', '99.7%'],
    [86_500, '86.5%', '13.5%'],
    [100_000, '100.0%', '0.0%'],
    [120_000, '100.0%', '0.0%'],
  ])('%p of 100,000 → %p used, %p remaining', (used, u, r) => {
    const p = formatQuotaPercents({ quota: 100_000, used });
    expect(p).toEqual({ used: u, remaining: r });
    expect(sum(p)).toBeCloseTo(100, 5);
  });

  it("shows the API's figures for a tiny use: 0.0% used, Within Limit", () => {
    // PR 2013 response: 0.5687 of 50,000 → percentageUsed 0, percentageRemaining 100.
    const item = { quota: 50000, used: 0.5687, remaining: 49999.4313, percentageUsed: 0, percentageRemaining: 100 };
    expect(formatQuotaPercents(item)).toEqual({ used: '0.0%', remaining: '100.0%' });
    expect(quotaStatus(item, 80)).toBe('within');
    expect(quotaRemaining(item)).toBe(49999.4313);
  });

  it('caps the API figures over the quota', () => {
    const item = { quota: 100, used: 125, remaining: -25, percentageUsed: 125, percentageRemaining: -25 };
    expect(formatQuotaPercents(item)).toEqual({ used: '100.0%', remaining: '0.0%' });
    expect(quotaRemaining(item)).toBe(0);
    expect(quotaStatus(item, 80)).toBe('exhausted');
  });

  it('rounds the API percentages to one decimal, adding up to 100.0%', () => {
    expect(formatQuotaPercents({ quota: 100000, used: 1960, percentageUsed: 1.96, percentageRemaining: 98.04 }))
      .toEqual({ used: '2.0%', remaining: '98.0%' });
    expect(formatQuotaPercents({ quota: 100, used: 99.95, percentageUsed: 99.95, percentageRemaining: 0.05 }))
      .toEqual({ used: '99.9%', remaining: '0.1%' });
  });

  it("never reads 100.0% used before it's exhausted", () => {
    expect(formatQuotaPercents({ quota: 100, used: 99.97, percentageUsed: 99.97, percentageRemaining: 0.03 }))
      .toEqual({ used: '99.9%', remaining: '0.1%' });
  });

  it('remaining never goes below 0', () => {
    expect(quotaRemaining({ quota: 100, used: 150 })).toBe(0);
  });
});

describe('months and reset date', () => {
  it('formats the billing month', () => {
    expect(formatBillingMonthLong('2026-12')).toBe('December 2026');
  });
  it('resets on the 1st of the next month, across a year end', () => {
    expect(formatQuotaResetDate('2026-12')).toBe('1 Jan 2027');
    expect(formatQuotaResetDate('2026-06')).toBe('1 Jul 2026');
  });
  it('reads the billing month in UTC, as billing does', () => {
    // 31 Dec 2026 20:00 UTC is already 1 Jan 2027 in IST, but usage still counts against December.
    expect(currentBillingMonth(new Date('2026-12-31T20:00:00Z'))).toBe('2026-12');
    expect(currentBillingMonth(new Date('2027-01-01T00:00:00Z'))).toBe('2027-01');
  });
});

describe('joinNames', () => {
  it('joins with commas and "and"', () => {
    expect(joinNames(['LLM'])).toBe('LLM');
    expect(joinNames(['LLM', 'ASR'])).toBe('LLM and ASR');
    expect(joinNames(['LLM', 'ASR', 'NMT'])).toBe('LLM, ASR and NMT');
  });
});

describe('buildInstitutionQuota', () => {
  // GET /usage-tenant?tenant_id=325 (trimmed): four Tiers held in Dec 2026.
  // The quota object as PR 2013 sends it (percentages to 0.01).
  const q = (limit: number, used: number) => {
    const percentageUsed = Math.round((used / limit) * 10000) / 100;
    return { billingMonth: '2026-12', limit, used, remaining: limit - used, percentageUsed, percentageRemaining: Math.round((100 - percentageUsed) * 100) / 100 };
  };
  const masterLlm = { taskType: 'llm', unit: 'tokens', quota: 100000, used: 1960, remaining: 98040, percentageUsed: 1.96, percentageRemaining: 98.04 };
  const usage = {
    tier: 'Master Tier',
    tierId: '42e40283-e46a-458b-8e6f-a9149e7637ca',
    tierBreakdown: [
      { tierId: '11a628aa-89c2-4cc3-a678-9654eabc8bd3', tierName: 'Automation Tier Basic', taskTypes: [
        { taskType: 'llm', unit: 'tokens', quota: q(9999999, 417) },
        { taskType: 'nmt', unit: 'characters', quota: q(9999999, 225) },
      ] },
      { tierId: '42e40283-e46a-458b-8e6f-a9149e7637ca', tierName: 'Master Tier', taskTypes: [
        { taskType: 'llm', unit: 'tokens', quota: q(100000, 1960) },
      ] },
      { tierId: '45b55a5c-cb2b-4878-9c4a-2149012e5274', tierName: 'ASR Basic', taskTypes: [
        { taskType: 'asr', unit: 'audio_minutes', quota: q(1e10, 1.3889) },
      ] },
      { tierId: 'c195875c-dcd3-40bc-99f8-22e4484c541e', tierName: 'Avatar Basic', taskTypes: [
        { taskType: 'asr', unit: 'audio_minutes', quota: q(1e10, 0.8772) },
        { taskType: 'tts', unit: 'characters', quota: q(1e10, 344) },
      ] },
    ],
  };
  const tenant = {
    tier_id: '42E40283-E46A-458B-8E6F-A9149E7637CA',
    tier_name: 'Master Tier',
    tier_limits: { rate_limit: null, quotas: [
      { task_type: 'llm', unit: 'tokens', monthly_quota: 100000 },
      { task_type: 'nmt', unit: 'characters', monthly_quota: 50000 },
    ] },
  };

  it('puts the current Tier first with its full quota list, then the earlier Tiers', () => {
    const result = buildInstitutionQuota(tenant, usage, '2026-11');
    expect(result.billingMonth).toBe('2026-12');
    expect(result.tiers.map((t) => [t.tierName, t.isCurrent])).toEqual([
      ['Master Tier', true],
      ['Automation Tier Basic', false],
      ['ASR Basic', false],
      ['Avatar Basic', false],
    ]);
    // NMT isn't used under Master Tier yet, so it comes from the Tier's limits.
    expect(result.tiers[0].items).toEqual([
      masterLlm,
      { taskType: 'nmt', unit: 'characters', quota: 50000, used: 0 },
    ]);
    // An earlier Tier's use stays with it.
    expect(result.tiers[1].items.map((i) => [i.taskType, i.used])).toEqual([['llm', 417], ['nmt', 225]]);
  });

  it("falls back to the response's tierId when the institution couldn't be read", () => {
    const result = buildInstitutionQuota(null, usage, '2026-11');
    expect(result.tiers[0]).toMatchObject({ tierName: 'Master Tier', isCurrent: true });
    expect(result.tiers[0].items).toEqual([masterLlm]);
  });

  // An institution read with no Tier assigned.
  const noTier = { tier_id: null as unknown as string, tier_name: null as unknown as string, tier_limits: null };

  it('has no current Tier when the institution has none, even though usage-tenant sends "unassigned"', () => {
    // usage-tenant for an institution with no Tier and no usage.
    const result = buildInstitutionQuota(noTier, { tier: 'Unassigned', tierId: 'unassigned', tierBreakdown: [] }, '2026-12');
    expect(result).toEqual({ billingMonth: '2026-12', tiers: [] });
  });

  it("doesn't mark an earlier Tier current when the institution has none now", () => {
    // Its Tier was removed after usage under Master Tier, so usage-tenant's tierId is still Master Tier.
    const result = buildInstitutionQuota(noTier, usage, '2026-11');
    expect(result.tiers.some((t) => t.isCurrent)).toBe(false);
    expect(result.tiers.map((t) => t.tierName)).toEqual(['Automation Tier Basic', 'Master Tier', 'ASR Basic', 'Avatar Basic']);
  });

  it('ignores "unassigned" when falling back after a failed institution read', () => {
    const result = buildInstitutionQuota(null, { tier: 'Unassigned', tierId: 'unassigned', tierBreakdown: [] }, '2026-12');
    expect(result.tiers).toEqual([]);
  });
});

describe('filterEnabledQuotaItems', () => {
  const items = [
    { taskType: 'llm', unit: 'tokens', quota: 1, used: 0 },
    { taskType: 'language-detection', unit: 'requests', quota: 1, used: 0 },
    { taskType: 'ner', unit: 'requests', quota: 1, used: 0 },
  ];
  it('keeps enabled task types, matching - and _ alike', () => {
    expect(filterEnabledQuotaItems(items, ['llm', 'language_detection']).map((i) => i.taskType)).toEqual(['llm', 'language-detection']);
  });
  it('keeps everything while the enabled set is unknown', () => {
    expect(filterEnabledQuotaItems(items, [])).toHaveLength(3);
  });
});

describe('outcomeRateHelpers', () => {
  const kpis = (success: string, failure: string): MeteringCell[] => [
    cell('total_requests', '2K'),
    { ...cell('successful', '1.9K'), helper: `${success}% success rate` },
    { ...cell('failed', '87'), helper: `${failure}% failure rate` },
  ];

  it("shows the API's two-decimal rates with one decimal", () => {
    expect(outcomeRateHelpers(kpis('95.62', '4.38'))).toEqual({
      successful: '95.6% success rate',
      failed: '4.4% failure rate',
    });
    expect(outcomeRateHelpers(kpis('100.00', '0.00'))).toEqual({
      successful: '100.0% success rate',
      failed: '0.0% failure rate',
    });
  });

  it('keeps the two rates adding up to 100.0%', () => {
    // Rounded separately, 95.65 and 4.35 would read 95.7% and 4.4%.
    expect(outcomeRateHelpers(kpis('95.65', '4.35'))).toEqual({
      successful: '95.7% success rate',
      failed: '4.3% failure rate',
    });
  });

  it('has no rates without traffic', () => {
    expect(outcomeRateHelpers([cell('total_requests', '0'), cell('successful', '0'), cell('failed', '0')]))
      .toEqual({ successful: undefined, failed: undefined });
  });
});
