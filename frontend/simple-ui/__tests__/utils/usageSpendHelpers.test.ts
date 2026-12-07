import {
  formatBillingMonth,
  formatSpendMoneyExact,
  spendBarColor,
  USAGE_SPEND_ACCENT,
  USAGE_SPEND_DANGER,
  USAGE_SPEND_WARNING,
} from '../../src/utils/usageSpendHelpers';
import { formatPeriodTitle } from '../../src/utils/meteringFormatters';

describe('Budget tab formatters', () => {
  it('keeps paise on period spend', () => {
    expect(formatSpendMoneyExact(0.42)).toBe('₹0.42');
    expect(formatSpendMoneyExact(120.5)).toBe('₹120.50');
  });

  it('formats a billing month', () => {
    expect(formatBillingMonth('2026-10')).toBe('Oct 2026');
    expect(formatBillingMonth('bad')).toBe('bad');
  });

  it('titles the selected period', () => {
    expect(formatPeriodTitle({ key: 'last_7_days' })).toBe('Last 7 days');
    expect(
      formatPeriodTitle({ key: 'custom', range: { from: '2026-10-01', to: '2026-10-08' } }),
    ).toBe('01 Oct – 08 Oct 2026');
  });
});

describe('spendBarColor', () => {
  it('turns amber from the given threshold and red from 100% used', () => {
    expect(spendBarColor(69, 70)).toBe(USAGE_SPEND_ACCENT);
    expect(spendBarColor(70, 70)).toBe(USAGE_SPEND_WARNING);
    expect(spendBarColor(99.9, 70)).toBe(USAGE_SPEND_WARNING);
    expect(spendBarColor(100, 70)).toBe(USAGE_SPEND_DANGER);
    expect(spendBarColor(101, 70)).toBe(USAGE_SPEND_DANGER);
  });
});
