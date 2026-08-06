const ACTION_LABELS = {
  initial_buy: '首次买入',
  add: '加仓',
  reduce: '减仓',
  take_profit: '止盈',
  stop_loss: '止损',
  exit: '退出',
};

const HORIZON_LABELS = {
  short: '短期 · 1–4 周',
  medium: '中期 · 3–12 月',
  long: '长期 · 1–3 年',
};

export const actionLabel = action => ACTION_LABELS[action] || action;
export const horizonLabel = horizon => HORIZON_LABELS[horizon] || horizon;
export const reportCanAdvise = (gate, horizon) => (
  gate?.passed === true && !gate.blocked_horizons?.includes(horizon)
);

export const formatPrice = value => (
  Number.isFinite(Number(value)) ? `¥${Number(value).toFixed(2)}` : '—'
);

export const formatPercent = value => (
  Number.isFinite(Number(value)) ? `${Number(value).toFixed(0)}%` : '—'
);
