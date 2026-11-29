import React, { useEffect, useState } from 'react';
import QuantLineChart from '../../components/quant/QuantLineChart';
import QuantPageHeader from '../../components/quant/QuantPageHeader';
import { fixed, percent, normalizedEquity, JobHistory, JobStatus, PlatformStatus, usePlatform, usePlatformJob } from '../../components/quant/PlatformShared';
import { submitJob } from './platformApi';
import './quant.css';

const COLORS=['#2563eb','#7c3aed','#087f5b','#e58a16'];
export default function QuantStockCompare() {
  const catalog=usePlatform(),job=usePlatformJob();
  const [stock,setStock]=useState('600000.SH'),[start,setStart]=useState('2021-01-04'),[end,setEnd]=useState('');
  const [selected,setSelected]=useState(['strategy-one-d23','strategy-one-ma']);
  useEffect(() => {if(!end && catalog.data?.latest_date) setEnd(catalog.data.latest_date);},[catalog.data?.latest_date]);
  const run=async () => {job.setError('');try {job.select(await submitJob({kind:'compare',strategy_ids:selected,start,end,stock}));} catch(e) {job.setError(e.message);}};
  const reports=job.result?.reports || [];
  return <div className="quant-page">
    <QuantPageHeader eyebrow="SINGLE STOCK LAB" title="单股多策略对比" description="比较同一股票在不同规则下的交易路径，完整保留策略版本和成交假设。" />
    <PlatformStatus data={catalog.data} error={catalog.error} />
    <div className="quant-preview-notice"><span>研究口径</span>策略一先计算全市场环境和排名，再只允许该股票开仓；这不是策略一的组合收益，也不是样本外证据。</div>
    <section className="quant-stock-query card"><label>股票代码<input aria-label="股票代码" value={stock} onChange={e => setStock(e.target.value.toUpperCase())} /></label><label>开始日期<input type="date" value={start} onChange={e => setStart(e.target.value)} /></label><label>结束日期<input type="date" max={catalog.data?.latest_date} value={end} onChange={e => setEnd(e.target.value)} /></label><button className="quant-primary-button" disabled={job.busy || !selected.length || !end || start>end || catalog.data?.status!=='ready'} onClick={run}>{job.busy?'正在比较…':'运行策略对比'}</button></section>
    <div className="quant-strategy-toggle-row">{catalog.definitions.map((x,i) => <button type="button" key={x.id} className={selected.includes(x.id)?'is-active':''} onClick={() => setSelected(s => s.includes(x.id)?s.filter(v => v!==x.id):[...s,x.id])}><i style={{background:COLORS[i%4]}} />{x.name}<span>{selected.includes(x.id)?'已选':'未选'}</span></button>)}</div>
    <JobHistory jobs={catalog.jobs} kind="compare" onSelect={job.select} /><JobStatus job={job.run} error={job.error} />
    {reports.length ? <><section className="quant-card card"><h3>{job.run.stock} · 独立账户净值（起点100）</h3><QuantLineChart series={reports.map((x,i) => ({name:x.strategy_definition.name,color:COLORS[i%4],values:normalizedEquity(x.equity_curve)}))} /></section><section className="quant-card card"><div className="quant-stock-table-wrap"><table className="quant-stock-table"><thead><tr><th>策略版本</th><th>年化收益</th><th>最大回撤</th><th>闭合交易胜率</th><th>利润因子</th><th>交易次数</th></tr></thead><tbody>{reports.map(x => <tr key={x.strategy_definition.id}><td>{x.strategy_definition.name}</td><td>{percent(x.metrics.annualized_return)}</td><td>{percent(x.metrics.max_drawdown)}</td><td>{percent(x.metrics.win_rate)}</td><td>{fixed(x.metrics.profit_factor)}</td><td>{fixed(x.metrics.trade_count,0)}</td></tr>)}</tbody></table></div><p className="platform-note">样本少时胜率不稳定；不按最高历史收益自动推荐。不同仓位预算下的年化不可直接归因于选股能力。</p></section></> : <div className="quant-empty-state card"><h3>选择版本，运行真实单股比较</h3><p>不再展示布局示例或虚构绩效。</p></div>}
  </div>;
}
