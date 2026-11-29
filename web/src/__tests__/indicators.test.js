import { expect, it } from 'vitest';
import { calcMACD } from '../indicators';

it('keeps the nine-period signal at seven when every DIF is seven', () => {
  const bars = Array.from({ length: 45 }, (_, i) => ({ close: i + 1 }));
  const { dif, dea, macd } = calcMACD(bars);
  expect(dea.slice(0, 33)).toEqual(Array(33).fill(null));
  for (let i = 33; i < bars.length; i++) {
    expect(dif[i]).toBeCloseTo(7, 10);
    expect(dea[i]).toBeCloseTo(7, 10);
    expect(macd[i]).toBeCloseTo(0, 10);
  }
});

it.each([0, 1, 12, 25])('keeps a short chart of %i bars aligned while MACD warms up', count => {
  const bars = Array.from({ length: count }, () => ({ close: 5 }));
  const expected = Array(count).fill(null);
  expect(calcMACD(bars)).toEqual({ dif: expected, dea: expected, macd: expected });
});
