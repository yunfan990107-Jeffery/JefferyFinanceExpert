import React from 'react';
import { money } from './InvestmentLedger';

export default function HstechStrategy({ manager }) {
  const pool=manager?.hstech;
  if (!pool) return null;
  const {action,signal,securities_value:value,reserved_cash:cash}=pool;
  const {entry_pe: entry, exit_pe: exit, target, core_cash_target: cashTarget, rule}=pool;
  const weekdays = ['周一','周二','周三','周四','周五','周六','周日'];
  const frequency = rule?.frequency === 'monthly' ? '按月定投' : `每${weekdays[rule?.weekday ?? 2]}定投`;
  const descriptions={
    buy:cash>0 ? '估值已达买入线。使用已确认专属预算，下单前复核估值、完整持仓和交易日。' :
      '当前买点已满足，暂无已确认的专属待买资金。下一笔资金到账后复核估值和完整持仓；届时仍达标即可安排，无须另等更低估值。',
    hold:'已有仓位继续持有，新增预算先留货基，等待下一次低估信号。',
    sell:value>0 ? '估值已回归：复核持仓后全部卖出。净回款留在恒科专属资金池，等待下一轮。' :
      '估值达到退出线，停止新增；如有尚未录入的恒科仓位，先核对后全部卖出。',
    verify:'等待同口径有效估值。专属预算继续留在货基，暂不生成买卖安排。',
  };
  const titles={buy:'达到低估买入线',hold:'持有与等待',sell:'达到估值退出线',verify:'待更新估值'};
  return <section className={`lt-card lt-tactical lt-tactical-${action}`} aria-labelledby="lt-hstech-title">
    <div className="lt-card-head"><div><span className="lt-kicker">VALUATION STRATEGY</span>
      <h2 id="lt-hstech-title">恒科战术资金池</h2><p>恒科目标 {target ?? 5}% · 核心货基目标 {cashTarget ?? 15}%</p><p>{frequency} · 估值达标才执行</p></div>
      <span className="lt-badge">{titles[action] ?? titles.verify}</span></div>
    <p className={action==='sell' ? 'lt-warning' : 'lt-tactical-action'}>{descriptions[action] ?? descriptions.verify}</p>
    <div className="lt-tactical-metrics">
      <div><span>最近同口径 PE</span><strong>{signal?.pe!=null ? `${Number(signal.pe).toFixed(2)} 倍` : '—'}</strong>
        <small>{signal ? `估值日 ${signal.date}` : '等待估值来源'}</small></div>
      <div><span>已录入恒科证券</span><strong>{money(value)}</strong><small>{value==null ? '持仓尚未确认' :
        pool.holding_date ? `持仓日 ${pool.holding_date}${pool.holding_stale ? ' · 请更新估值' : ''}` : '实际估值，不含待买现金'}</small></div>
      <div><span>已确认专属待买现金</span><strong>{money(cash)}</strong><small>含预算积存及已登记卖出回款</small></div>
    </div>
    <ol className="lt-tactical-steps" aria-label="恒科估值操作规则">
      <li aria-current={action==='buy' ? 'step' : undefined}><strong>PE ≤ {entry}</strong><span>使用已到期的预算买入</span></li>
      <li aria-current={action==='hold' ? 'step' : undefined}><strong>{entry} &lt; PE &lt; {exit}</strong><span>持有，新增预算等待</span></li>
      <li aria-current={action==='sell' ? 'step' : undefined}><strong>PE ≥ {exit}</strong><span>全部卖出，回款留池</span></li>
    </ol>
    {pool.error && <p className="lt-scope-note" role="status">{pool.error}</p>}
    <details className="lt-execution-check"><summary>估值来源、资金归属与执行方式</summary>
      <p>核心货基与恒科资金池单列。恒科目标包含证券市值和专属待买现金，实际占比随行情变化。</p>
      <p>点击更新估值时读取<a href={signal?.source ?? pool.source} target="_blank" rel="noreferrer">同源加权 PE</a>。观察日后复核，估值超过 {pool.max_age_days ?? 14} 天暂停使用。</p>
      <p>买卖完成后把回单发给助手录入；卖出回款是内部资金循环，不计为新增本金。更新完整估值后再安排下一轮。</p>
    </details>
  </section>;
}
