import {
  BUDGET_SORT_ACCESSORS,
  budgetAssignment,
  budgetScopeFor,
  budgetScopeKey,
  budgetStatusOf,
  budgetUtilisation,
  buildBudgetRows,
  countByStatus,
  riskCounts,
  filterBudgetRows,
  periodDayCount,
  spendChangePct,
  spendStats,
  tiersOf,
} from '../../src/utils/usageBudgetModel';
import type { ApplicationBudgetLine, BudgetLine, BudgetLines, SpendActivity, SpendBucket } from '../../src/types/usageBudget';

/** The budget-status config's default Nearing Exhaustion threshold. */
const NEARING = 80;

const fig = (allocated: number | null, spent: number) => ({ allocated, spent });

const app = (id: string, allocated: number | null, spent: number): ApplicationBudgetLine => ({
  kind: 'application',
  id,
  name: `App ${id}`,
  budget: fig(allocated, spent),
});

const period = (from: string, to: string) => ({
  key: 'custom' as const,
  from,
  to,
  start: `${from}T00:00:00.000Z`,
  end: `${to}T00:00:00.000Z`,
  timezone: 'Asia/Kolkata',
});

const linesOf = <L extends BudgetLine>(lines: L[], byLine: BudgetLines['byLine'] = {}): BudgetLines<L> => ({
  level: 'institution',
  period: period('2026-11-30', '2026-11-30'),
  lines,
  byLine,
  periodTotal: Object.values(byLine).reduce((sum, l) => sum + l.spend, 0),
  activity: null,
});

describe('budget scope', () => {
  it('picks the level from what is selected', () => {
    expect(budgetScopeFor(null)).toEqual({ level: 'platform' });
    expect(budgetScopeFor('')).toEqual({ level: 'platform' });
    expect(budgetScopeFor('t1')).toEqual({ level: 'institution', tenantId: 't1' });
    expect(budgetScopeFor('t1', '42')).toEqual({ level: 'application', tenantId: 't1', applicationId: '42' });
  });

  it('gives each scope a distinct key', () => {
    const keys = [
      budgetScopeKey({ level: 'platform' }),
      budgetScopeKey({ level: 'institution', tenantId: 't1' }),
      budgetScopeKey({ level: 'institution', tenantId: 't2' }),
      budgetScopeKey({ level: 'application', tenantId: 't1', applicationId: '1' }),
    ];
    expect(new Set(keys).size).toBe(keys.length);
  });
});

describe('budgetStatusOf', () => {
  it.each([
    [null, 0, 'none'],
    [0, 0, 'none'],
    [0, 50, 'none'],
    [1000, 0, 'within'],
    [1000, 799.99, 'within'],
    [1000, 800, 'nearing'],
    [1000, 999.99, 'nearing'],
    [1000, 1000, 'exhausted'],
    [1000, 1200, 'exhausted'],
  ])('allocated %p, spent %p → %s', (allocated, spent, expected) => {
    expect(budgetStatusOf(fig(allocated, spent), NEARING)).toBe(expected);
  });
});

describe('configurable Nearing Exhaustion threshold', () => {
  it('uses the configured % instead of 80', () => {
    expect(budgetStatusOf(fig(1000, 700), 70)).toBe('nearing');
    expect(budgetStatusOf(fig(1000, 699), 70)).toBe('within');
    expect(budgetStatusOf(fig(1000, 850), 90)).toBe('within');
    expect(budgetStatusOf(fig(1000, 900), 90)).toBe('nearing');
    // 100% stays Exhausted whatever the threshold.
    expect(budgetStatusOf(fig(1000, 1000), 90)).toBe('exhausted');
  });

  it('flows into the counts', () => {
    const lines = [app('1', 100, 75), app('2', 100, 85)];
    expect(countByStatus(lines, 80)).toMatchObject({ nearing: 1, within: 1 });
    expect(countByStatus(lines, 70)).toMatchObject({ nearing: 2, within: 0 });
  });
});

describe('budgetUtilisation', () => {
  it('splits used / remaining to one decimal, adding up to 100', () => {
    const u = budgetUtilisation(fig(1_000_000, 591_000), NEARING);
    expect(u).toMatchObject({ status: 'within', usedPct: 59.1, remainingPct: 40.9, remaining: 409_000, overspent: 0 });
  });

  it('shows an exhausted budget as 100% used and nothing remaining', () => {
    expect(budgetUtilisation(fig(200_000, 200_000), NEARING)).toMatchObject({
      status: 'exhausted',
      usedPct: 100,
      remainingPct: 0,
      remaining: 0,
    });
  });

  it('never lets rounding contradict the status', () => {
    // 99.996% is still Nearing Exhaustion, so it must not read "100% used".
    expect(budgetUtilisation(fig(100_000, 99_996), NEARING)).toMatchObject({ status: 'nearing', usedPct: 99.9, remainingPct: 0.1 });
    // Any spend shows as at least 0.1% used.
    expect(budgetUtilisation(fig(1_000_000, 10), NEARING)).toMatchObject({ usedPct: 0.1, remainingPct: 99.9 });
    expect(budgetUtilisation(fig(1_000_000, 0), NEARING)).toMatchObject({ usedPct: 0, remainingPct: 100 });
  });

  it('clamps an overspent budget and reports the overspend', () => {
    expect(budgetUtilisation(fig(1000, 1250), NEARING)).toMatchObject({
      status: 'exhausted',
      usedPct: 100,
      remainingPct: 0,
      remaining: 0,
      overspent: 250,
    });
  });

  it('has no figures without a budget', () => {
    expect(budgetUtilisation(fig(null, 0), NEARING)).toEqual({
      status: 'none',
      allocated: null,
      spent: 0,
      remaining: null,
      overspent: 0,
      usedPct: null,
      remainingPct: null,
    });
  });
});

describe('countByStatus', () => {
  it('counts every status, including empty ones', () => {
    const lines = [app('1', 100, 100), app('2', 100, 85), app('3', 100, 10), app('4', 100, 20), app('5', null, 0)];
    expect(countByStatus(lines, NEARING)).toEqual({ exhausted: 1, nearing: 1, within: 2, none: 1 });
    expect(countByStatus([], NEARING)).toEqual({ exhausted: 0, nearing: 0, within: 0, none: 0 });
  });
});

describe('riskCounts', () => {
  it("takes Exhausted and No Budget from the API, Nearing from the lines, and Within as the rest", () => {
    // 10 institutions; the lines list only the 4 with usage in the period.
    const fromLines = { exhausted: 1, nearing: 1, within: 2, none: 0 };
    expect(riskCounts({ exhausted: 2, none: 3 }, 10, fromLines)).toEqual({ exhausted: 2, nearing: 1, within: 4, none: 3 });
  });

  it('always adds up to the total', () => {
    const counts = riskCounts({ exhausted: 3, none: 2 }, 6, { exhausted: 0, nearing: 4, within: 0, none: 0 });
    expect(counts).toEqual({ exhausted: 3, nearing: 1, within: 0, none: 2 });
  });
});

describe('buildBudgetRows', () => {
  const lines = [app('1', 100, 50), app('2', null, 0)];

  it('joins spend by line id; a line with no entry spent nothing', () => {
    const rows = buildBudgetRows(
      linesOf(lines, { '1': { spend: 12.5, tiers: [{ tierId: 't', tierName: 'Gold', spend: 12.5 }] } }),
      NEARING,
    );
    expect(rows.map((r) => r.periodSpend)).toEqual([12.5, 0]);
    expect(rows[0].utilisation.status).toBe('within');
    expect(rows[0].tiers).toHaveLength(1);
    expect(rows[1].tiers).toEqual([]);
  });
});

describe('budgetAssignment', () => {
  it('reports what is not yet assigned', () => {
    expect(budgetAssignment(fig(1000, 0), [app('1', 300, 0), app('2', 200, 0), app('3', null, 0)])).toEqual({
      allocated: 1000,
      assigned: 500,
      unassigned: 500,
      overAssignedBy: 0,
    });
  });

  it('reports over-assignment', () => {
    expect(budgetAssignment(fig(1000, 0), [app('1', 800, 0), app('2', 400, 0)])).toMatchObject({
      unassigned: 0,
      overAssignedBy: 200,
    });
  });

  it('is null when there is no budget to assign', () => {
    expect(budgetAssignment(fig(null, 0), [app('1', 100, 0)])).toBeNull();
  });
});

describe('periodDayCount', () => {
  it.each([
    ['2026-11-30', '2026-11-30', 1],
    ['2026-11-24', '2026-11-30', 7],
    ['2026-11-01', '2026-12-31', 61],
  ])('%s to %s is %i day(s)', (from, to, days) => {
    expect(periodDayCount({ from, to })).toBe(days);
  });

  it('falls back to one day for a bad range', () => {
    expect(periodDayCount({ from: '2026-12-02', to: '2026-12-01' })).toBe(1);
    expect(periodDayCount({ from: 'x', to: 'y' })).toBe(1);
  });
});

describe('spendStats', () => {
  const bucket = (day: number, spend: number, linesSpending = 1): SpendBucket => ({
    start: `2026-11-${String(day).padStart(2, '0')}T00:00:00+05:30`,
    end: `2026-11-${String(day + 1).padStart(2, '0')}T00:00:00+05:30`,
    spend,
    linesSpending,
  });
  const activity = (overrides: Partial<SpendActivity> = {}): SpendActivity => ({
    granularity: 'day',
    total: 300,
    previousTotal: 200,
    averagePerDay: 100,
    highestDay: bucket(25, 200, 2),
    linesTotal: 6,
    buckets: [bucket(24, 0, 0), bucket(25, 200, 2), bucket(26, 100)],
    ...overrides,
  });

  it('without spend activity, divides the period total by the days in the period', () => {
    expect(spendStats({ period: period('2026-11-24', '2026-11-30'), periodTotal: 700, activity: null })).toEqual({
      total: 700,
      granularity: 'day',
      average: 100,
      previousTotal: null,
      changePct: null,
      highest: null,
      buckets: [],
      linesTotal: null,
    });
  });

  it('is zero with no spend', () => {
    expect(spendStats({ period: period('2026-11-30', '2026-11-30'), periodTotal: 0, activity: null }).average).toBe(0);
  });

  it("takes the figures from the API's spend activity, not the lines", () => {
    const a = activity();
    const stats = spendStats({ period: period('2026-11-24', '2026-11-26'), periodTotal: 999, activity: a });
    expect(stats).toEqual({
      total: 300,
      granularity: 'day',
      average: 100,
      previousTotal: 200,
      changePct: 50,
      highest: a.highestDay,
      buckets: a.buckets,
      linesTotal: 6,
    });
  });

  it('has no highest day when nothing was spent', () => {
    const stats = spendStats({
      period: period('2026-11-24', '2026-11-26'),
      periodTotal: 0,
      activity: activity({ total: 0, highestDay: bucket(24, 0, 0) }),
    });
    expect(stats.highest).toBeNull();
  });
});

describe('spendChangePct', () => {
  it.each([
    [300, 200, 50],
    [100, 300, -66.7],
    [200, 200, 0],
  ])('%p against %p is %p%', (current, previous, pct) => {
    expect(spendChangePct(current, previous)).toBe(pct);
  });

  it('is unknown when the previous period had no spend', () => {
    expect(spendChangePct(100, 0)).toBeNull();
  });
});

describe('table filtering and sorting', () => {
  const inst = (id: string, name: string, tier: { id: string; name: string } | null, allocated: number | null, spent: number) => ({
    kind: 'institution' as const,
    id,
    name,
    tier,
    budget: fig(allocated, spent),
  });
  const gold = { id: 'g', name: 'Gold' };
  const basic = { id: 'b', name: 'Basic' };
  const rows = buildBudgetRows(
    linesOf([
      inst('1', 'Agri Board', gold, 100, 100),
      inst('2', 'Health Dept', basic, 100, 85),
      inst('3', 'Schools', gold, 100, 10),
      inst('4', 'Courts', null, null, 0),
    ]),
    NEARING,
  );
  const names = (rs: typeof rows) => rs.map((r) => r.line.name);

  it('searches by name, case-insensitively', () => {
    expect(names(filterBudgetRows(rows, { search: '  HEALTH ', status: null, tierId: null }))).toEqual(['Health Dept']);
  });

  it('filters by status and tier together', () => {
    expect(names(filterBudgetRows(rows, { search: '', status: 'exhausted', tierId: null }))).toEqual(['Agri Board']);
    expect(names(filterBudgetRows(rows, { search: '', status: null, tierId: 'g' }))).toEqual(['Agri Board', 'Schools']);
    expect(filterBudgetRows(rows, { search: '', status: 'nearing', tierId: 'g' })).toEqual([]);
  });

  it('matches API Keys on the masked key too', () => {
    const keys = buildBudgetRows(
      linesOf([{ kind: 'apiKey' as const, id: 'k', name: 'Production', maskedKey: 'ak_live_••••3f9c', isActive: true, isCurrent: true, budget: fig(10, 1) }]),
      NEARING,
    );
    expect(filterBudgetRows(keys, { search: '3f9c', status: null, tierId: null })).toHaveLength(1);
  });

  it('sorts lines with no budget below every funded line', () => {
    const byUtil = [...rows].sort((a, b) => Number(BUDGET_SORT_ACCESSORS.util(b)) - Number(BUDGET_SORT_ACCESSORS.util(a)));
    expect(names(byUtil)).toEqual(['Agri Board', 'Health Dept', 'Schools', 'Courts']);
  });

  it('lists the distinct current tiers by name', () => {
    expect(tiersOf(rows)).toEqual([basic, gold]);
  });
});
