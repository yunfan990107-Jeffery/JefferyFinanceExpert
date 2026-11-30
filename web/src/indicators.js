// Technical indicators for candlestick charts

export function calcEMA(data, period) {
  return smoothEMA(data.map(bar => bar.close), period);
}

function smoothEMA(values, period) {
  // pandas ewm(span=period, adjust=False, ignore_na=False).
  const alpha = 2 / (period + 1);
  let ema = null;
  let previousWeight = 1;
  return values.map(value => {
    if (ema !== null) previousWeight *= 1 - alpha;
    if (!Number.isFinite(value)) return ema;
    ema = ema === null ? value : (previousWeight * ema + alpha * value) / (previousWeight + alpha);
    previousWeight = 1;
    return ema;
  });
}

export function calcMACD(data) {
  const ema12 = calcEMA(data, 12);
  const ema26 = calcEMA(data, 26);
  const dif = ema12.map((value, i) => value === null ? null : value - ema26[i]);
  const dea = smoothEMA(dif, 9);
  const macd = dif.map((value, i) => value === null ? null : 2 * (value - dea[i]));
  return { dif, dea, macd };
}

export function calcKDJ(data, n = 9) {
  if (!data.length) return { k: [], d: [], j: [] };
  // Mirror calc_kdj: shorter initial windows contribute, with K/D seeded at 50.
  const k = [50], d = [50], j = [50];
  for (let i = 1; i < data.length; i++) {
    let hh = -Infinity, ll = Infinity;
    for (let t = Math.max(0, i - n + 1); t <= i; t++) {
      if (Number.isFinite(data[t].high)) hh = Math.max(hh, data[t].high);
      if (Number.isFinite(data[t].low)) ll = Math.min(ll, data[t].low);
    }
    const rsv = Number.isFinite(hh) && Number.isFinite(ll) && Number.isFinite(data[i].close) && hh !== ll
      ? ((data[i].close - ll) / (hh - ll)) * 100 : 50;
    k[i] = 2 / 3 * k[i - 1] + rsv / 3;
    d[i] = 2 / 3 * d[i - 1] + k[i] / 3;
    j[i] = 3 * k[i] - 2 * d[i];
  }
  return { k, d, j };
}
