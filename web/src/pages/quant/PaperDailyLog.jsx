import React, { useEffect, useState } from 'react';
import { apiRequest } from '../../api';

const decisions = {
  buy_queued: '收盘后已生成下一交易日的模拟买单。',
  risk_halted: '账户风控暂停新开仓；原有持仓仍按规则退出。',
  market_blocked: '大盘开仓条件未通过，未生成新买单。',
  no_raw_signals: '大盘允许开仓，但当天没有原始技术信号。',
  no_quality_signals: '大盘允许开仓，但没有原始信号通过现金流与估值筛选。',
  no_eligible_signals: '大盘允许开仓，但当天没有最终合格信号。',
  entry_not_queued: '有合格信号，但没有生成新买单；账本未记录逐股未发单原因。',
  details_unavailable: '未生成新买单；筛选快照不可核验，不能确认具体原因。',
};
const orderReasons = { entry:'买入信号', stop_loss:'7% 成本止损', max_holding:'持有期到期',
  st_approx:'ST 风险退出', pending_exit:'卖单顺延' };
const rejects = { suspended:'停牌', limit_locked:'涨跌停锁定', t_plus_one:'T+1 限制',
  insufficient_cash:'现金不足', insufficient_position:'可卖持仓不足', invalid_lot:'整手限制',
  universe_ineligible:'交易资格不符', data_quality:'数据质量不足', volume_capacity:'可成交量不足' };
const side = order => order.side === 'buy' ? '买入' : '卖出';
const ratio = value => value == null ? '—' : `${(100 * value).toFixed(2)}%`;

function ItemList({ rows, render }) {
  return rows.length > 0 && <ul className="paper-log-items">
    {rows.map((row, index) => <li key={`${row.order_id || row.ts_code}-${index}`}>{render(row)}</li>)}
  </ul>;
}

function DailySteps({ log }) {
  const unfilled = log.attempts.filter(order => order.status !== 'filled');
  const buys = log.fills.filter(fill => fill.side === 'buy').length;
  const buysQueued = log.orders.filter(order => order.side === 'buy').length;
  const { market, screening } = log;
  return <dl className="paper-log-steps">
    <div><dt>开盘模拟</dt><dd>
      <p>{log.fills.length ? `买入成交 ${buys} 笔 · 卖出成交 ${log.fills.length - buys} 笔` : '当天没有模拟成交。'}</p>
      <ItemList rows={log.fills} render={fill => `${fill.ts_code} · ${side(fill)} ${fill.quantity} 股 · ${fill.price} 元`} />
      <ItemList rows={unfilled} render={order => `${order.ts_code} · ${side(order)}未成交：${rejects[order.reject_reason] || order.reject_reason || '账本未记录原因'}`} />
    </dd></div>
    <div><dt>收盘决策</dt><dd>
      <p><strong>{decisions[log.decision] || '已记录收盘决策。'}</strong></p>
      {screening.raw != null
        ? <p>原始信号 {screening.raw} 只 · 现金流与估值通过 {screening.cash} 只 · 最终合格 {screening.eligible} 只</p>
        : <p>原始筛选明细不可核验 · 账本合格信号 {screening.eligible} 只</p>}
      {market && <p className="paper-log-note">
        {market.passed ? (market.breadth_rebound ? '大盘放行：宽度回升' : '大盘放行：强反弹') : '大盘未放行'}
        {' · '}站上 20 日线 {ratio(market.above_ma20)}（五日前 {ratio(market.prior_ma20)}）
        {' · '}上涨家数占比 {ratio(market.advancers)}
      </p>}
    </dd></div>
    <div><dt>后续指令</dt><dd>
      <p>{log.orders.length ? `计划于 ${log.next_open.slice(0, 10)} 开盘尝试：买入 ${buysQueued} 笔 · 卖出 ${log.orders.length - buysQueued} 笔。` : '没有留给下一交易日的买卖指令。'}</p>
      <ItemList rows={log.orders} render={order => `${order.ts_code} · ${side(order)} ${order.quantity} 股 · ${orderReasons[order.reason] || order.reason || '模拟指令'}`} />
    </dd></div>
  </dl>;
}

export default function PaperDailyLog({ curve, latest, refreshKey }) {
  const [picked, setPicked] = useState('');
  const [result, setResult] = useState(null);
  const day = picked || latest;
  useEffect(() => {
    if (!day) return;
    const controller = new AbortController();
    apiRequest(`/api/strategy-platform/paper-holdings/log/${day}`, { signal: controller.signal })
      .then(log => { if (!controller.signal.aborted) setResult({ day, log }); })
      .catch(error => { if (!controller.signal.aborted) setResult({ day, error: error.message }); });
    return () => controller.abort();
  }, [day, refreshKey]);
  const current = result?.day === day ? result : null;
  return <section className="card paper-card paper-daily-log" aria-labelledby="paper-daily-title">
    <div className="paper-log-header">
      <div><h3 id="paper-daily-title">每日操作日志</h3><p>记录每个已结算日的成交、筛选理由和待执行指令；空仓日也保留。</p></div>
      {latest && <label>日志日期<select value={picked} onChange={event => setPicked(event.target.value)}>
        <option value="">最近结算 · {latest}</option>
        {curve.slice().reverse().filter(row => row.day !== latest || picked === latest)
          .map(row => <option key={row.day} value={row.day}>{row.day}</option>)}
      </select></label>}
    </div>
    {!day ? <p className="paper-empty">尚无已结算的交易日。</p>
      : current?.error ? <p role="alert" className="paper-warning">操作日志读取失败：{current.error}</p>
      : current?.log ? <DailySteps log={current.log} />
      : <p className="paper-empty" role="status">正在读取当日操作…</p>}
  </section>;
}
