import React, { useEffect, useState } from 'react';
import { apiRequest } from '../../api';
import PaperDailyLog from './PaperDailyLog';
import './paperHoldings.css';

const yuan = new Intl.NumberFormat('zh-CN', { style: 'currency', currency: 'CNY' });
const money = x => x == null ? '—' : yuan.format(x);
const pct = x => x == null ? '—' : `${x > 0 ? '+' : ''}${(x * 100).toFixed(2)}%`;
const statusText = {
  not_scheduled: '等待首次运行', waiting_session: '等待交易日', syncing: '同步量化数据',
  waiting_data: '等待量化数据', calculating: '计算模拟账本', complete: '结算已完成', paused: '账本已暂停',
};
const reasons = { entry: '买入信号', stop_loss: '7% 成本止损', max_holding: '持有期到期',
  st_approx: 'ST 风险退出', pending_exit: '卖单顺延' };
const sideText = value => value === 'buy' ? '买入' : '卖出';
const tone = value => value > 0 ? 'paper-up' : value < 0 ? 'paper-down' : '';

function NavCurve({ rows }) {
  if (rows.length < 2) return <p className="paper-empty">积累两个结算日后展示净值走势。</p>;
  let min = rows[0].nav, max = min;
  for (const row of rows) { min = Math.min(min, row.nav); max = Math.max(max, row.nav); }
  const range = Math.max(1, max - min);
  const points = rows.map(({nav}, i) => `${10 + 780 * i / (rows.length - 1)},${85 - 65 * (nav - min) / range}`).join(' ');
  return <figure className="paper-curve">
    <svg viewBox="0 0 800 100" role="img" aria-label="模拟账户净值走势图" preserveAspectRatio="none">
      <path d="M10 20H790 M10 53H790 M10 85H790" stroke="var(--border)" fill="none" />
      <polyline points={points} stroke="var(--primary)" strokeWidth="2.5" vectorEffect="non-scaling-stroke" fill="none" />
    </svg>
    <figcaption><span>{rows[0].day} · {money(rows[0].nav)}</span><span>{rows.at(-1).day} · {money(rows.at(-1).nav)}</span></figcaption>
  </figure>;
}

function Table({ title, columns, rows, empty }) {
  return <section className="card paper-card">
    <h3>{title} <small>{rows.length} 条</small></h3>
    {!rows.length ? <p className="paper-empty">{empty}</p> : <div className="paper-table-wrap" tabIndex={0}>
      <table className="paper-table" aria-label={title}>
        <thead><tr>{columns.map(([name]) => <th key={name} scope="col">{name}</th>)}</tr></thead>
        <tbody>{rows.map((row, i) => <tr key={`${row.order_id || row.ts_code}-${i}`}>
          {columns.map(([name, field]) => <td key={name}>{typeof field === 'function' ? field(row) : row[field]}</td>)}
        </tr>)}</tbody>
      </table>
    </div>}
  </section>;
}

const positions = [['股票代码','ts_code'],['入场日','entry_date'],['股数','shares'],
  ['持仓成本', r => money(r.average_cost)], ['估值价', r => `${money(r.price)}${r.quote_carried ? '（沿用）' : ''}`],
  ['市值',r => money(r.market_value)],['浮动盈亏', r => <span className={tone(r.unrealized_pnl)}>{money(r.unrealized_pnl)}</span>]];
const orders = [['股票代码','ts_code'],['信号日','signal_date'],['方向',r => sideText(r.side)],
  ['数量','quantity'],['原因', r => reasons[r.reason] || r.reason]];
const fills = [['成交日','trade_date'],['股票代码','ts_code'],['方向',r => sideText(r.side)],['数量','quantity'],
  ['模拟成交价', r => money(r.price)], ['费用', r => money(r.commission+r.stamp_duty+r.transfer_fee)]];

export default function PaperHoldings() {
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [refreshKey, refresh] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    async function load() {
      try {
        const next = await apiRequest('/api/strategy-platform/paper-holdings', { signal: controller.signal });
        if (!controller.signal.aborted) { setData(next); setError(''); }
      } catch (err) { if (!controller.signal.aborted) setError(err.message); }
    }
    load();
    const timer = setInterval(load, 30000);
    return () => { controller.abort(); clearInterval(timer); };
  }, [refreshKey]);
  const task = data?.task || {};
  const metrics = data && [
    ['总资产',money(data.nav)], ['可用现金',money(data.cash)],
    ['持仓市值',money(data.market_value),`${data.nav ? (100*data.market_value/data.nav).toFixed(1) : '0.0'}% 仓位`],
    ['当日收益',pct(data.daily_return),null,data.daily_return], ['累计收益',pct(data.total_return),null,data.total_return],
  ];
  return <div className="paper-page" aria-label="模拟持仓">
    <header className="paper-header">
      <div><span className="paper-kicker">前瞻模拟 · 独立账户</span><h2>模拟持仓</h2>
        <p>策略一 · D23 原版 · 不发送实盘订单</p></div>
      <button type="button" className="btn" onClick={() => refresh(n => n + 1)}>刷新账本</button>
    </header>
    {error && <p className="card paper-warning" role="alert">账本读取失败：{error}。没有执行新的模拟交易。</p>}
    {!data && !error && <p role="status">正在读取模拟账本…</p>}
    {data && <>
      <div className="paper-state card" role="status">
        <strong>{statusText[task.status] || '状态未知'}</strong>
        <span>北京时间 {data.schedule || '18:30'} · 最近结算 {data.latest_session || '尚无'}</span>
        {task.data_through && <span>量化数据截至 {task.data_through}</span>}
        {task.next_session && <span>下一交易日 {task.next_session}</span>}
        {task.stage && <span>{task.stage}</span>}
        {task.detail && <p>{task.detail}</p>}
        {data.risk_halted && <p>触及模拟风控线，暂停新开仓，保留退出执行。</p>}
      </div>
      <section className="paper-metrics" aria-label="账户概览">
        {metrics.map(([label,value,note,sign]) => <article className="card paper-metric" key={label}>
          <span>{label}</span><strong className={tone(sign)}>{value}</strong>{note && <small>{note}</small>}
        </article>)}
      </section>
      <PaperDailyLog curve={data.curve} latest={data.latest_session} refreshKey={refreshKey} />
      <section className="card paper-card"><h3>账户净值</h3><NavCurve rows={data.curve} /></section>
      <Table title="当前持仓" columns={positions} rows={data.positions} empty="暂无持仓" />
      <Table title="待执行指令" columns={orders} rows={data.orders} empty="暂无待执行指令" />
      <Table title="最近模拟成交" columns={fills} rows={data.fills} empty="暂无模拟成交" />
    </>}
  </div>;
}
