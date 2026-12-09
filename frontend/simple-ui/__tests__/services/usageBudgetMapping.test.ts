import {
  apiKeyLines,
  applicationLines,
  applicationSummary,
  institutionLines,
  institutionSummary,
  platformSummary,
  spendActivity,
  statusCountsFromApi,
} from '../../src/services/usageBudgetMapping';
import type {
  ApplicationUsageDetailDto,
  SpendActivityDto,
  TenantUsagePageItem,
} from '../../src/services/dto/schemas/usageBudget';

const period = {
  key: 'today' as const,
  from: '2026-12-08',
  to: '2026-12-08',
  start: '2026-12-07T18:30:00.000Z',
  end: '2026-12-08T18:30:00.000Z',
  timezone: 'Asia/Kolkata',
};

const money = (amount: number) => ({ amount });

const activityDto: SpendActivityDto = {
  granularity: 'hour',
  total: 12,
  previousTotal: 8,
  averagePerBucket: 0.5,
  highestBucket: { start: '2026-12-08T10:00:00+05:30', end: '2026-12-08T11:00:00+05:30', spend: 7, entitiesSpending: 2 },
  entitiesTotal: 5,
  buckets: [
    { start: '2026-12-08T10:00:00+05:30', end: '2026-12-08T11:00:00+05:30', spend: 7, entitiesSpending: 2 },
    { start: '2026-12-08T11:00:00+05:30', end: '2026-12-08T12:00:00+05:30', spend: 5, entitiesSpending: 1 },
  ],
};

describe('spendActivity', () => {
  it('maps the spend activity block, entities as lines', () => {
    expect(spendActivity(activityDto)).toEqual({
      granularity: 'hour',
      total: 12,
      previousTotal: 8,
      averagePerBucket: 0.5,
      highestBucket: { start: '2026-12-08T10:00:00+05:30', end: '2026-12-08T11:00:00+05:30', spend: 7, linesSpending: 2 },
      linesTotal: 5,
      buckets: [
        { start: '2026-12-08T10:00:00+05:30', end: '2026-12-08T11:00:00+05:30', spend: 7, linesSpending: 2 },
        { start: '2026-12-08T11:00:00+05:30', end: '2026-12-08T12:00:00+05:30', spend: 5, linesSpending: 1 },
      ],
    });
  });

  it('is null when the API sends none', () => {
    expect(spendActivity(undefined)).toBeNull();
    expect(spendActivity(null)).toBeNull();
    expect(spendActivity({ ...activityDto, highestBucket: null })?.highestBucket).toBeNull();
  });
});

describe('platformSummary', () => {
  it('maps the budget block and the API status counts', () => {
    const summary = platformSummary({
      budget: {
        institutions: 3,
        allocated: 101500,
        spent: 500,
        totalInstitutions: 4,
        statusCounts: { exhausted: 0, nearingExhaustion: 1, withinLimit: 2 },
      },
    });
    expect(summary.subject.budget).toEqual({ allocated: 101500, spent: 500 });
    expect(summary.lineTotal).toBe(4);
    // noBudget left out: what the other three don't cover.
    expect(summary.statusCounts).toEqual({ exhausted: 0, nearing: 1, within: 2, none: 1 });
  });

  it('has no allocated budget when no institution has one, and no counts until the API sends them', () => {
    const summary = platformSummary({ budget: { institutions: 0, allocated: 0, spent: 0 } });
    expect(summary.subject.budget.allocated).toBeNull();
    expect(summary.lineTotal).toBeNull();
    expect(summary.statusCounts).toBeNull();
  });
});

describe('statusCountsFromApi', () => {
  it('uses noBudget when sent', () => {
    expect(statusCountsFromApi({ exhausted: 1, nearingExhaustion: 0, withinLimit: 0, noBudget: 5 }, 2)).toMatchObject({
      none: 5,
    });
  });

  it('is zero No Budget when neither noBudget nor a total is known', () => {
    expect(statusCountsFromApi({ exhausted: 1, nearingExhaustion: 0, withinLimit: 0 }, null).none).toBe(0);
  });
});

describe('institutionLines', () => {
  const item = (overrides: Partial<TenantUsagePageItem>): TenantUsagePageItem => ({
    tenantId: 't1',
    tenantName: 'Agri Board',
    tier: 'Gold',
    tierId: 'g',
    periodSpend: 30,
    budget: { limit: 1000, spent: 400 },
    tierBreakdown: [],
    ...overrides,
  });

  it('maps budget, tier and spend per tier in the period', () => {
    const result = institutionLines(
      [
        item({
          tierBreakdown: [
            { tierId: 'b', tierName: 'Basic', taskTypes: [{ periodUsage: { cost: 5 } }, { periodUsage: { cost: 5 } }] },
            { tierId: 'g', tierName: 'Gold', taskTypes: [{ periodUsage: { cost: 20 } }] },
          ],
        }),
        item({ tenantId: 't2', tenantName: '', tierId: 'unassigned', tier: 'Unassigned', periodSpend: 12 }),
      ],
      period,
    );
    expect(result.lines[0]).toEqual({
      kind: 'institution',
      id: 't1',
      name: 'Agri Board',
      budget: { allocated: 1000, spent: 400 },
      tier: { id: 'g', name: 'Gold' },
    });
    expect(result.byLine.t1.tiers).toEqual([
      { tierId: 'b', tierName: 'Basic', spend: 10 },
      { tierId: 'g', tierName: 'Gold', spend: 20 },
    ]);
    // Unassigned tier → none; missing name → the id.
    expect(result.lines[1]).toMatchObject({ name: 't2', tier: null });
    expect(result.periodTotal).toBe(42);
    expect(result.period).toBe(period);
    expect(result.activity).toBeNull();
  });

  it('carries the spend activity of the list', () => {
    expect(institutionLines([item({})], period, activityDto).activity?.linesTotal).toBe(5);
  });
});

describe('institution level', () => {
  it('maps the applications summary to the overview', () => {
    const summary = institutionSummary('t1', 'Agri Board', {
      totalApplications: 3,
      allocatedBudget: money(900),
      spendBudget: money(100),
    });
    expect(summary).toEqual({
      level: 'institution',
      subject: { id: 't1', name: 'Agri Board', budget: { allocated: 900, spent: 100 } },
      lineTotal: 3,
      statusCounts: null,
    });
  });

  it('maps applications with string ids and their spend in the period', () => {
    const result = applicationLines(
      [
        { applicationId: 7, name: 'Chatbot', allocatedBudget: money(500), spendBudget: money(50), periodSpend: money(5) },
        { applicationId: 8, name: 'OCR', allocatedBudget: money(0), spendBudget: money(0), periodSpend: money(0) },
      ],
      period,
    );
    expect(result.lines.map((l) => l.id)).toEqual(['7', '8']);
    expect(result.lines[0].budget).toEqual({ allocated: 500, spent: 50 });
    expect(result.byLine['7']).toEqual({ spend: 5 });
    expect(result.periodTotal).toBe(5);
    expect(result.activity).toBeNull();
  });

  it('carries the spend activity of the list', () => {
    expect(applicationLines([], period, activityDto).activity?.total).toBe(12);
  });
});

describe('application level', () => {
  const detail: ApplicationUsageDetailDto = {
    period,
    applicationId: 7,
    applicationName: 'Chatbot',
    allocatedBudget: money(500),
    spendBudget: money(60),
    apiKeys: [
      { keyId: 1, keyName: 'Prod', maskedKey: 'ak_••••3f9c', isActive: true, allocatedBudget: money(300), spendBudget: money(50), periodSpend: money(4) },
      { keyId: 2, keyName: 'Old', maskedKey: 'ak_••••a1b2', isActive: false, allocatedBudget: money(100), spendBudget: money(10), periodSpend: money(0) },
    ],
  };

  it('maps the application to the overview', () => {
    expect(applicationSummary(detail)).toEqual({
      level: 'application',
      subject: { id: '7', name: 'Chatbot', budget: { allocated: 500, spent: 60 } },
      lineTotal: 2,
      statusCounts: null,
    });
  });

  it('maps API Keys, keeping inactive ones', () => {
    const result = apiKeyLines(detail);
    expect(result.lines[1]).toEqual({
      kind: 'apiKey',
      id: '2',
      name: 'Old',
      maskedKey: 'ak_••••a1b2',
      isActive: false,
      budget: { allocated: 100, spent: 10 },
    });
    expect(result.byLine['1']).toEqual({ spend: 4 });
    expect(result.periodTotal).toBe(4);
    expect(result.period).toBe(period);
    expect(result.activity).toBeNull();
  });

  it('carries the spend activity of the application', () => {
    expect(apiKeyLines({ ...detail, spendActivity: activityDto }).activity?.granularity).toBe('hour');
  });
});
