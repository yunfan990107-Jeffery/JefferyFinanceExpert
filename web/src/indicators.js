// Technical indicators for candlestick charts

export function calcEMA(data, period) {
  const result = new Array(data.length).fill(null);
  if (data.length < period) return result;
  const alpha = 2 / (period + 1);
  let sum = 0;
  for (let i = 0; i < period; i++) sum += data[i].close;
  let ema = sum / period;
  result[period - 1] = ema;
  for (let i = period; i < data.length; i++) {
    ema = data[i].close * alpha + ema * (1 - alpha);
    result[i] = ema;
  }
  return result;
}

export function calcMACD(data) {
  const ema12 = calcEMA(data, 12);
  const slowPeriod = 26;
  const signalPeriod = 9;
  const ema26 = calcEMA(data, slowPeriod);
  const firstDif = slowPeriod - 1;
  const firstSignal = firstDif + signalPeriod - 1;
  const signalAlpha = 2 / (signalPeriod + 1);
  const dif = new Array(data.length).fill(null);
  const dea = new Array(data.length).fill(null);
  const macd = new Array(data.length).fill(null);
  let initialDifSum = 0;
  for (let i = firstDif; i < data.length; i++) {
    dif[i] = ema12[i] - ema26[i];
    if (i < firstSignal) {
      initialDifSum += dif[i];
      continue;
    }
    // Seed the 9-period signal with its mean, then smooth from that value.
    dea[i] = i === firstSignal
      ? (initialDifSum + dif[i]) / signalPeriod
      : dea[i - 1] + signalAlpha * (dif[i] - dea[i - 1]);
    macd[i] = 2 * (dif[i] - dea[i]);
  }
  return { dif, dea, macd };
}

export function calcKDJ(data, n = 9) {
  const k = new Array(data.length).fill(null);
  const d = new Array(data.length).fill(null);
  const j = new Array(data.length).fill(null);
  let kPrev = 50, dPrev = 50;
  for (let i = n - 1; i < data.length; i++) {
    let hh = -Infinity, ll = Infinity;
    for (let t = i - n + 1; t <= i; t++) {
      if (data[t].high > hh) hh = data[t].high;
      if (data[t].low < ll) ll = data[t].low;
    }
    const rsv = hh !== ll ? ((data[i].close - ll) / (hh - ll)) * 100 : 50;
    const kVal = 2 / 3 * kPrev + 1 / 3 * rsv;
    const dVal = 2 / 3 * dPrev + 1 / 3 * kVal;
    k[i] = kVal; d[i] = dVal; j[i] = 3 * kVal - 2 * dVal;
    kPrev = kVal; dPrev = dVal;
  }
  return { k, d, j };
}
