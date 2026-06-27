// Technical indicators for candlestick charts

export function calcEMA(data, period) {
  const result = new Array(data.length).fill(null);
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
  const ema26 = calcEMA(data, 26);
  const dif = new Array(data.length).fill(null);
  const dea = new Array(data.length).fill(null);
  const macd = new Array(data.length).fill(null);
  for (let i = 25; i < data.length; i++) {
    if (ema12[i] != null && ema26[i] != null) dif[i] = ema12[i] - ema26[i];
  }
  const alpha = 2 / (9 + 1);
  let deaVal = 0, count = 0;
  for (let i = 25; i < data.length; i++) {
    if (dif[i] != null) {
      if (count < 9) { deaVal += dif[i]; count++; }
      else deaVal = dif[i] * alpha + deaVal * (1 - alpha);
      if (count === 9) { dea[i] = deaVal / 9; count++; }
      else if (count > 9) dea[i] = deaVal;
    }
  }
  for (let i = 0; i < data.length; i++) {
    if (dif[i] != null && dea[i] != null) macd[i] = (dif[i] - dea[i]) * 2;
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
