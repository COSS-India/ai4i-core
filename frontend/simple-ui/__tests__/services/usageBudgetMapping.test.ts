import {
  apiKeyLines,
  applicationLines,
  applicationSummary,
  institutionLines,
  institutionSummary,
  platformSummary,
  apiKeySpendActivity,
  applicationSpendActivity,
  institutionSpendActivity,
} from '../../src/services/usageBudgetMapping';
import type {
  ApplicationUsageDetailDto,
  ApiKeySpendActivityDto,
  ApplicationSpendActivityDto,
  InstitutionSpendActivityDto,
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

const HOUR_10 = { start: '2026-12-08T10:00:00+05:30', end: '2026-12-08T11:00:00+05:30' };
const HOUR_11 = { start: '2026-12-08T11:00:00+05:30', end: '2026-12-08T12:00:00+05:30' };
const DAY_8 = { start: '2026-12-08T00:00:00+05:30', end: '2026-12-09T00:00:00+05:30' };

const activityDto: InstitutionSpendActivityDto = {
  granularity: 'hour',
  total: 12,
  previousTotal: 8,
  averagePerDay: 12,
  highestDay: { ...DAY_8, spend: 12, institutionSpending: 3 },
  institutionTotal: 5,
  buckets: [
    { ...HOUR_10, spend: 7, institutionSpending: 2 },
    { ...HOUR_11, spend: 5, institutionSpending: 1 },
  ],
};

const expectedActivity = {
  granularity: 'hour',
  total: 12,
  previousTotal: 8,
  averagePerDay: 12,
  highestDay: { ...DAY_8, spend: 12, linesSpending: 3 },
  linesTotal: 5,
  buckets: [
    { ...HOUR_10, spend: 7, linesSpending: 2 },
    { ...HOUR_11, spend: 5, linesSpending: 1 },
  ],
};

const applicationActivityDto: ApplicationSpendActivityDto = {
  ...activityDto,
  highestDay: { ...DAY_8, spend: 12, applicationSpending: 3 },
  applicationTotal: 5,
  buckets: [
    { ...HOUR_10, spend: 7, applicationSpending: 2 },
    { ...HOUR_11, spend: 5, applicationSpending: 1 },
  ],
};

const apiKeyActivityDto: ApiKeySpendActivityDto = {
  ...activityDto,
  highestDay: { ...DAY_8, spend: 12, apiKeySpending: 3 },
  apiKeyTotal: 5,
  buckets: [
    { ...HOUR_10, spend: 7, apiKeySpending: 2 },
    { ...HOUR_11, spend: 5, apiKeySpending: 1 },
  ],
};

describe('spend activity', () => {
  it("maps each scope's line counts to lines", () => {
    expect(institutionSpendActivity(activityDto)).toEqual(expectedActivity);
    expect(applicationSpendActivity(applicationActivityDto)).toEqual(expectedActivity);
    expect(apiKeySpendActivity(apiKeyActivityDto)).toEqual(expectedActivity);
  });

  it('is null when the API sends none', () => {
    expect(institutionSpendActivity(undefined)).toBeNull();
    expect(applicationSpendActivity(null)).toBeNull();
    expect(apiKeySpendActivity(undefined)).toBeNull();
    expect(institutionSpendActivity({ ...activityDto, highestDay: null })?.highestDay).toBeNull();
  });
});

describe('platformSummary', () => {
  it('counts every institution: those with a budget plus those without, with Exhausted and No Budget from the API', () => {
    const summary = platformSummary({
      budget: { institutions: 5, allocated: 101500, spent: 500, exceededTenants: 1, noBudgetInstitutions: 2 },
    });
    expect(summary.subject.budget).toEqual({ allocated: 101500, spent: 500 });
    expect(summary.lineTotal).toBe(7);
    expect(summary.apiStatusCounts).toEqual({ exhausted: 1, none: 2 });
  });

  it('has no allocated budget when no institution has one', () => {
    const summary = platformSummary({
      budget: { institutions: 0, allocated: 0, spent: 0, exceededTenants: 0, noBudgetInstitutions: 4 },
    });
    expect(summary.subject.budget.allocated).toBeNull();
    expect(summary.lineTotal).toBe(4);
  });

  it('has no total or counts until the API sends noBudgetInstitutions', () => {
    const summary = platformSummary({ budget: { institutions: 3, allocated: 900, spent: 0, exceededTenants: 1 } });
    expect(summary.lineTotal).toBeNull();
    expect(summary.apiStatusCounts).toBeNull();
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
  it("takes the institution's own budget, not the sum of its applications' budgets", () => {
    const summary = institutionSummary(
      't1',
      'Agri Board',
      { budget: { limit: 100000, spent: 1250 } },
      { totalApplications: 3, allocatedBudget: money(60000), spendBudget: money(1000) },
    );
    expect(summary).toEqual({
      level: 'institution',
      subject: { id: 't1', name: 'Agri Board', budget: { allocated: 100000, spent: 1250 } },
      lineTotal: 3,
      apiStatusCounts: null,
    });
  });

  it('has no budget when the institution has none, even if its applications do', () => {
    const summary = institutionSummary(
      't1',
      'Agri Board',
      { budget: { limit: 0, spent: 0 } },
      { totalApplications: 2, allocatedBudget: money(500), spendBudget: money(0) },
    );
    expect(summary.subject.budget).toEqual({ allocated: 0, spent: 0 });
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
    expect(applicationLines([], period, applicationActivityDto).activity?.total).toBe(12);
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
      { keyId: 2, keyName: 'Old', maskedKey: 'ak_••••a1b2', isActive: false, isCurrent: false, allocatedBudget: money(100), spendBudget: money(10), periodSpend: money(0) },
    ],
  };

  it('maps the application to the overview', () => {
    expect(applicationSummary(detail)).toEqual({
      level: 'application',
      subject: { id: '7', name: 'Chatbot', budget: { allocated: 500, spent: 60 } },
      lineTotal: 2,
      apiStatusCounts: null,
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
      isCurrent: false,
      budget: { allocated: 100, spent: 10 },
    });
    // No isCurrent from the API: falls back to isActive.
    expect(result.lines[0].isCurrent).toBe(true);
    expect(result.byLine['1']).toEqual({ spend: 4 });
    expect(result.periodTotal).toBe(4);
    expect(result.period).toBe(period);
    expect(result.activity).toBeNull();
  });

  it('carries the spend activity of the application', () => {
    expect(apiKeyLines({ ...detail, spendActivity: apiKeyActivityDto }).activity?.granularity).toBe('hour');
  });
});
