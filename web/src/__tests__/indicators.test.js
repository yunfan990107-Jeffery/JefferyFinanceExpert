import { expect, it } from 'vitest';
import { calcKDJ, calcMACD } from '../indicators';
import { gapChecks, gapSample, sampleChecks, sampleCount } from './fixtures/indicator-parity.json';

const sample = Array.from({ length: sampleCount }, (_, i) => {
  const close = 10 + i * i % 17 + i / 4;
  return { close, high: close + 5, low: close - 1 };
});

it.each([[sample, sampleChecks], [gapSample, gapChecks]])('matches registered Python indicator values', (bars, checks) => {
  const { dif, dea, macd } = calcMACD(bars);
  const { k, d, j } = calcKDJ(bars);
  for (const [index, ...expected] of checks) {
    [dif, dea, macd, k, d, j].forEach((series, i) => {
      if (expected[i] === null) expect(series[index]).toBeNull();
      else expect(series[index]).toBeCloseTo(expected[i], 8);
    });
  }
});

it('returns aligned empty results when there are no bars', () => {
  expect(calcMACD([])).toEqual({ dif: [], dea: [], macd: [] });
  expect(calcKDJ([])).toEqual({ k: [], d: [], j: [] });
});
