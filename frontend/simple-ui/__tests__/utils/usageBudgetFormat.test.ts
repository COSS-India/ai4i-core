import {
  formatBucketRange,
  formatBucketTick,
  formatInr,
  formatInrAxis,
  formatInrFull,
  formatPct,
} from '../../src/utils/usageBudgetFormat';

describe('formatInr', () => {
  it.each([
    [1_000_000, '₹10.00L'],
    [591_000, '₹5.91L'],
    [200_000, '₹2.00L'],
    [12_500_000, '₹1.25Cr'],
    [4_090, '₹4,090'],
    [99_999.4, '₹99,999'],
    [37.89, '₹37.89'],
    [250, '₹250'],
    [0, '₹0'],
    [-1_500, '-₹1,500'],
  ])('%p → %s', (n, expected) => {
    expect(formatInr(n)).toBe(expected);
  });

  it('shows a dash for missing values', () => {
    expect(formatInr(null)).toBe('—');
    expect(formatInr(undefined)).toBe('—');
    expect(formatInr(Number.NaN)).toBe('—');
  });

  it('gives exact figures for hover titles', () => {
    expect(formatInrFull(1_000_000)).toBe('₹10,00,000');
    expect(formatInrFull(4089.95)).toBe('₹4,089.95');
    expect(formatInrFull(null)).toBe('—');
  });
});

describe('formatPct', () => {
  it('always shows one decimal place', () => {
    expect(formatPct(59.1)).toBe('59.1%');
    expect(formatPct(100)).toBe('100.0%');
    expect(formatPct(50)).toBe('50.0%');
    expect(formatPct(0)).toBe('0.0%');
    expect(formatPct(null)).toBe('—');
  });

  it('rounds halves up', () => {
    // 65.35 is stored as 65.3499…, which plain toFixed(1) shows as 65.3%.
    expect(formatPct((1307 / 2000) * 100)).toBe('65.4%');
  });
});

describe('formatInrAxis', () => {
  it.each([
    [0, '₹0'],
    [500, '₹500'],
    [1_000, '₹1K'],
    [1_500, '₹1.5K'],
    [4_000, '₹4K'],
    [250_000, '₹2.5L'],
    [10_000_000, '₹1Cr'],
    [-2_000, '-₹2K'],
  ])('%p → %s', (n, expected) => {
    expect(formatInrAxis(n)).toBe(expected);
  });
});

describe('spend bucket labels (IST)', () => {
  const hour = { start: '2026-12-08T08:30:00.000Z', end: '2026-12-08T09:30:00.000Z' };
  const day = { start: '2026-12-07T18:30:00.000Z', end: '2026-12-08T18:30:00.000Z' };
  const week = { start: '2026-11-30T00:00:00+05:30', end: '2026-12-07T00:00:00+05:30' };

  it('labels axis ticks by the hour or the day', () => {
    expect(formatBucketTick(hour.start, 'hour')).toBe('14:00');
    expect(formatBucketTick(day.start, 'day')).toBe('8 Dec');
    expect(formatBucketTick(week.start, 'week')).toBe('30 Nov');
  });

  it('gives the full bucket for the tooltip, ending a week on its last day', () => {
    expect(formatBucketRange(hour, 'hour')).toBe('8 Dec 2026, 14:00–15:00');
    expect(formatBucketRange(day, 'day')).toBe('8 Dec 2026');
    expect(formatBucketRange(week, 'week')).toBe('30 Nov – 6 Dec 2026');
  });

  it('shows a dash for a bad instant', () => {
    expect(formatBucketTick('x', 'day')).toBe('—');
    expect(formatBucketRange({ start: 'x', end: 'y' }, 'day')).toBe('—');
  });
});
