import { describe, expect, it } from 'vitest';
import { actionLabel, horizonLabel, reportCanAdvise } from '../reportFormat';

describe('report format', () => {
  it('maps action and horizon labels', () => {
    expect(actionLabel('initial_buy')).toBe('首次买入');
    expect(horizonLabel('medium')).toBe('中期 · 3–12 月');
  });

  it('blocks advice when quality fails', () => {
    expect(reportCanAdvise(
      { passed: false, blocked_horizons: ['short', 'medium', 'long'] },
      'medium',
    )).toBe(false);
  });
});
