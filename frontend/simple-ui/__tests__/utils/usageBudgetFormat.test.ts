import { formatInr, formatInrFull, formatPct } from '../../src/utils/usageBudgetFormat';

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
  it('drops a trailing .0, as in the design', () => {
    expect(formatPct(59.1)).toBe('59.1%');
    expect(formatPct(100)).toBe('100%');
    expect(formatPct(0)).toBe('0%');
    expect(formatPct(null)).toBe('—');
  });
});
