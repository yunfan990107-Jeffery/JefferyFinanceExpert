import React, { useEffect, useState } from 'react';
import QuantPageHeader from '../../components/quant/QuantPageHeader';
import QuantLineChart from '../../components/quant/QuantLineChart';
import QuantMetric from '../../components/quant/QuantMetric';
import { fixed, percent, JobHistory, JobStatus, PlatformStatus, StrategyDefinition, usePlatform, usePlatformJob } from '../../components/quant/PlatformShared';
import { submitJob, getPaper } from './platformApi';
import LegacyQuantBacktest from './LegacyQuantBacktest';
import './quant.css';

export default function QuantBacktest() {
  const catalog=usePlatform(),job=usePlatformJob();
  const [strategy,setStrategy]=useState('strategy-one-d23'),[start,setStart]=useState('2021-01-04'),[end,setEnd]=useState('');
  const [legacy,setLegacy]=useState(false),[paper,setPaper]=useState(null);
  useEffect(() => {if(!end && catalog.data?.latest_date) setEnd(catalog.data.latest_date);},[catalog.data?.latest_date]);
  useEffect(() => {let alive=true;getPaper().then(x => {if(alive) setPaper(x);}).catch(() => {if(alive) setPaper({status:'unavailable'});});return () => {alive=false;};},[]);
  const report=job.result?.reports?.[0],metrics=report?.metrics || {};
  const run=async e => {e.preventDefault();job.setError('');try {job.select(await submitJob({kind:'backtest',strategy_ids:[strategy],start,end}));} catch(e) {job.setError(e.message);}};
  if(legacy) return <><button className="platform-secondary" onClick={() => setLegacy(false)}>返回通用策略平台</button><LegacyQuantBacktest /></>;
  return <div className="quant-page">
    <QuantPageHeader eyebrow="VERSIONED STRATEGY LAB" title="策略回测研究" description="同一策略定义驱动选股与回测。参数修改另存实验版本，冻结版本保持只读。" />
    <PlatformStatus data={catalog.data} error={catalog.error} />
    <div className="platform-research-grid"><aside>
      <form className="quant-form card quant-config-panel" onSubmit={run}>
        <label>策略版本<select aria-label="策略版本" value={strategy} onChange={e => setStrategy(e.target.value)}>{catalog.definitions.map(x => <option key={x.id} value={x.id}>{x.name}</option>)}</select></label>
        <div className="quant-form-row"><label>开始日期<input aria-label="开始日期" type="date" value={start} onChange={e => setStart(e.target.value)} /></label><label>结束日期<input aria-label="结束日期" type="date" value={end} max={catalog.data?.latest_date} onChange={e => setEnd(e.target.value)} /></label></div>
        <p className="platform-note">独立空仓账户 · 次日开盘成交 · 每侧20bp滑点另计费用。策略一初始100万元；实验资金与仓位以版本定义为准。</p>
        <button className="quant-primary-button" disabled={job.busy || !end || start>end || !catalog.definitions.length || catalog.data?.status!=='ready'}>{job.busy?'正在回测…':'运行回测'}</button>
        <JobStatus job={job.run} error={job.error} />
      </form>
      <JobHistory jobs={catalog.jobs} kind="backtest" onSelect={job.select} />
      <StrategyDefinition definition={catalog.definitions.find(x => x.id===strategy)} onCreated={child => {catalog.reload();setStrategy(child.id);}} />
    </aside><main>
      {report ? <>
        <div className="quant-preview-notice"><span>历史回放</span>{report.strategy_definition.name} · {report.sample_start} — {report.sample_end}；不是未触碰样本外结果。</div>
        <section className="quant-metric-grid"><QuantMetric label="年化收益" value={percent(metrics.annualized_return)} detail="成本后账户收益" /><QuantMetric label="最大回撤" value={percent(metrics.max_drawdown)} /><QuantMetric label="闭合交易胜率" value={percent(metrics.win_rate)} detail={`${fixed(metrics.trade_count,0)}笔`} /><QuantMetric label="利润因子" value={fixed(metrics.profit_factor)} detail="总盈利 / 总亏损" /></section>
        <section className="quant-card card"><div className="quant-section-heading"><h3>账户净值</h3><small>{report.equity_curve.length}个交易日</small></div><QuantLineChart series={[{name:report.strategy_definition.name,color:'#2563eb',values:report.equity_curve.map(x => x.nav)}]} /><p className="platform-note">{report.warning}</p></section>
        <details className="quant-card card"><summary>成交记录 · {report.trades.length}条</summary><div className="quant-stock-table-wrap"><table className="quant-stock-table"><thead><tr><th>日期</th><th>股票</th><th>方向</th><th>股数</th><th>成交价</th><th>原因</th></tr></thead><tbody>{report.trades.slice(-200).map((x,i) => <tr key={i}><td>{x.trade_date}</td><td>{x.ts_code}</td><td>{x.side==='buy'?'买入':'卖出'}</td><td>{x.quantity}</td><td>{fixed(x.price)}</td><td>{x.reason}</td></tr>)}</tbody></table></div><small>页面展示最近200条，完整记录保存在运行报告中。</small></details>
        <section className="quant-card card"><h3>结果边界</h3><ul className="quant-limit-list">{report.limitations.map(x => <li key={x.id}>{x.statement}</li>)}</ul></section>
      </> : <div className="quant-empty-state card"><h3>运行一个明确版本，获取真实报告</h3><p>不展示示例收益。长历史任务可能耗时较长，可从最近任务重新打开结果。</p></div>}
      <section className="quant-card card platform-paper"><h3>冻结模拟 · 只读状态</h3><p>{paper?.message || (paper?.status==='unavailable'?'模拟账本暂不可读':'模拟账户尚无可展示记录')}</p><strong>前瞻记录 {paper?.prospective_records ?? '—'}</strong><p className="platform-note">查看历史回测不会追加模拟订单；每日运行仍使用独立执行命令，不会自动下单。</p></section>
      <button type="button" className="platform-secondary" onClick={() => setLegacy(true)}>打开旧版回测工作台</button>
    </main></div>
  </div>;
}
