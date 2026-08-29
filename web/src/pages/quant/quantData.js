export const QUANT_STRATEGIES = [
  { id: 'zg_combo_v2', name: 'Z 哥严格组合 v2', short: '组合', path: 'config/quant/strategies/zg_combo_v2.json', description: 'B1、砖型图与双上五同日全部成立' },
  { id: 'zg_b1_only_v2', name: '严格 B1 v2', short: 'B1', path: 'config/quant/strategies/zg_b1_only_v2.json', description: '四项条件全部满足，尾盘收盘成交' },
  { id: 'zg_brick_strong_v2', name: '强砖型标准退出 v2', short: '砖型', path: 'config/quant/strategies/zg_brick_strong_v2.json', description: '强砖型买入并采用标准分层退出' },
  { id: 'zg_brick_ultrashort_v2', name: '强砖型超短退出 v2', short: '砖超短', path: 'config/quant/strategies/zg_brick_ultrashort_v2.json', description: '次日绿砖或之后首次转绿即清仓' },
  { id: 'double_up_five_only_v2', name: '双上五 v2', short: '双上五', path: 'config/quant/strategies/double_up_five_only_v2.json', description: '最近五日上穿 MA5 且当前量大于五日均量' },
];

export const QUANT_FACTORS = [
  { id: 'b1', name: 'B1', color: '#2563eb', description: '超卖、双线、黄线位置和量能共振' },
  { id: 'brick', name: '砖型图', color: '#7c3aed', description: '绿转红、柱体强度与黄线位置' },
  { id: 'doubleFive', name: '双上五', color: '#0f9f76', description: '上穿 MA5、站稳 MA5 且成交量放大' },
];

export const ZG_EXIT_RULES = [
  { id: 'signalCandleStop', name: '信号 K 线止损', description: '收盘跌破买入信号 K 线最低价时全部退出' },
  { id: 'closeBelowYellow', name: '黄线破位', description: '收盘跌破黄线时全部退出' },
  { id: 'profitBackToCost', name: '盈利回落成本线', description: '持仓曾盈利后回落至平均成本线时全部退出' },
  { id: 'didiStop', name: '滴滴止损', description: '连续两根阴线，第二根收盘跌破前阴线最低价' },
  { id: 'failedEscape', name: '4 日未脱离成本', description: '第 4 个交易日最大涨幅仍小于 3% 时全部退出' },
  { id: 's1s2', name: 'S1 / S2', description: 'S1 大阴线加 1.5 倍量卖出 50%，S2 反弹巨量十字清仓' },
  { id: 'bbiFlight', name: '放飞与 BBI', description: '浮盈达到 5% 后连续两根 3% 阳线卖出 50%，剩余仓位连续两日跌破 BBI 清仓' },
  { id: 'brickTurnsGreen', name: '砖型转绿', description: '超短路线中次日绿砖或之后首次转绿全部退出' },
];

const PRESETS = {
  zg_combo_v2: { factors: ['b1', 'brick', 'doubleFive'], combination: 'all', exitRules: ['signalCandleStop', 'closeBelowYellow', 'profitBackToCost', 'didiStop', 'failedEscape', 's1s2', 'bbiFlight'] },
  zg_b1_only_v2: { factors: ['b1'], combination: 'all', exitRules: ['signalCandleStop', 'closeBelowYellow', 'profitBackToCost', 'didiStop', 'failedEscape', 's1s2', 'bbiFlight'] },
  zg_brick_strong_v2: { factors: ['brick'], combination: 'all', exitRules: ['signalCandleStop', 'closeBelowYellow', 'profitBackToCost', 'didiStop', 'failedEscape', 's1s2', 'bbiFlight'] },
  zg_brick_ultrashort_v2: { factors: ['brick'], combination: 'all', exitRules: ['signalCandleStop', 'closeBelowYellow', 'profitBackToCost', 'didiStop', 'failedEscape', 'brickTurnsGreen'] },
  double_up_five_only_v2: { factors: ['doubleFive'], combination: 'all', exitRules: ['signalCandleStop', 'closeBelowYellow', 'profitBackToCost', 'didiStop', 'failedEscape', 's1s2', 'bbiFlight'] },
};

export function buildStrategyDraft(strategyId) {
  const preset = PRESETS[strategyId] || PRESETS.zg_combo_v2;
  return {
    factors: [...preset.factors],
    combination: preset.combination,
    minimumScore: 65,
    weights: { b1: 33, brick: 34, doubleFive: 33 },
    buyParams: {
      b1JThreshold: 16,
      b1VolumeSpike: 2.4,
      b1PassCount: 4,
      brickStrength: 0.67,
      brickFreshness: 5,
      doubleFiveLookback: 5,
      doubleFiveVolumeCap: 2.5,
    },
    exitRules: [...preset.exitRules],
    sellParams: { s1Decline: 3, s1VolumeRatio: 1.5, bbiBreakDays: 2, failedEscapeRunup: 3 },
    risk: { signalStopBuffer: 0, escapeProfit: 5, failedEscapeDays: 4 },
  };
}

export const PREVIEW_EQUITY = {
  strategy: [100, 101, 99, 104, 107, 106, 112, 110, 117, 121, 119, 128, 132, 130, 138, 142],
  benchmark: [100, 100, 98, 101, 103, 102, 105, 104, 108, 110, 109, 113, 115, 114, 118, 120],
};

export const PREVIEW_STOCKS = [
  { code: '600519.SH', name: '贵州茅台', score: 86, b1: 92, brick: 78, doubleFive: 88, signal: '组合信号', risk: '正常', change: 1.2 },
  { code: '600036.SH', name: '招商银行', score: 81, b1: 84, brick: 80, doubleFive: 79, signal: '双上五', risk: '正常', change: 0.6 },
  { code: '601318.SH', name: '中国平安', score: 77, b1: 75, brick: 86, doubleFive: 70, signal: '强砖型', risk: '观察', change: -0.4 },
  { code: '600900.SH', name: '长江电力', score: 73, b1: 82, brick: 69, doubleFive: 68, signal: 'B1', risk: '正常', change: 0.3 },
];

export const PREVIEW_COMPARISON = [
  { id: 'zg_combo_v2', name: '严格组合 v2', return: 28.6, drawdown: -8.4, winRate: 61.2, profitFactor: 1.68, trades: 42, stability: 86 },
  { id: 'zg_b1_only_v2', name: '严格 B1 v2', return: 21.4, drawdown: -10.9, winRate: 58.6, profitFactor: 1.43, trades: 36, stability: 74 },
  { id: 'zg_brick_strong_v2', name: '强砖型标准 v2', return: 18.7, drawdown: -7.2, winRate: 63.0, profitFactor: 1.51, trades: 27, stability: 80 },
  { id: 'zg_brick_ultrashort_v2', name: '强砖型超短 v2', return: 16.2, drawdown: -6.8, winRate: 60.4, profitFactor: 1.45, trades: 55, stability: 72 },
  { id: 'double_up_five_only_v2', name: '双上五 v2', return: 24.1, drawdown: -13.6, winRate: 55.4, profitFactor: 1.37, trades: 48, stability: 66 },
];
