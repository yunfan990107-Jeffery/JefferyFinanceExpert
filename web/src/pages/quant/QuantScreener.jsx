import React, { useEffect, useMemo, useState } from 'react';
import QuantPageHeader from '../../components/quant/QuantPageHeader';
import { fixed, JobHistory, JobStatus, PlatformStatus, StrategyDefinition, usePlatform, usePlatformJob } from '../../components/quant/PlatformShared';
import PlatformSignalDetail from '../../components/quant/PlatformSignalDetail';
import { submitJob } from './platformApi';
import './quant.css';

export default function QuantScreener() {
  const catalog=usePlatform(), job=usePlatformJob();
  const [strategy,setStrategy]=useState('strategy-one-d23'), [day,setDay]=useState('');
  const [query,setQuery]=useState(''), [selected,setSelected]=useState(null), [limit,setLimit]=useState(30);
  useEffect(() => {if(!day && catalog.data?.latest_date) setDay(catalog.data.latest_date);},[catalog.data?.latest_date]);
  const report=job.result?.reports?.[0];
  const rows=useMemo(() => (report?.candidates || []).filter(x => `${x.ts_code}${x.name || ''}`.includes(query)),[report,query]);
  const run=async () => {job.setError('');setSelected(null);try {job.select(await submitJob({kind:'screen',strategy_ids:[strategy],start:day,end:day}));} catch(e) {job.setError(e.message);}};
  return <div className="quant-page">
    <QuantPageHeader eyebrow="STRATEGY SCREENER" title="量化策略选股" description="冻结版本、完整市场门槛和原始排序；候选名单与账户执行指令严格分开。" />
    <PlatformStatus data={catalog.data} error={catalog.error} />
    <section className="quant-screen-controls card">
      <label>策略版本<select aria-label="策略版本" value={strategy} onChange={e => setStrategy(e.target.value)}>{catalog.definitions.map(x => <option value={x.id} key={x.id}>{x.name}</option>)}</select></label>
      <label>信号日期<input aria-label="信号日期" type="date" value={day} onChange={e => setDay(e.target.value)} max={catalog.data?.latest_date} /></label>
      <label>搜索结果<input value={query} onChange={e => {setQuery(e.target.value);setLimit(30);}} placeholder="代码 / 名称，不改变原始排名" /></label>
      <button className="quant-primary-button" type="button" disabled={job.busy || !day || !catalog.definitions.length || catalog.data?.status!=='ready'} onClick={run}>{job.busy?'正在计算…':'运行策略选股'}</button>
    </section>
    <JobHistory jobs={catalog.jobs} kind="screen" onSelect={job.select} /><JobStatus job={job.run} error={job.error} />
    {report ? <>
      <section className={`platform-market card ${report.metadata.market_allowed?'is-allowed':'is-blocked'}`}><div><small>{report.strategy.name} · {report.signal_date}</small><h3>{report.metadata.market_reason}</h3><p>{report.warning}</p></div><strong>{report.candidates.length}<small>只候选</small></strong></section>
      <div className="platform-result-heading"><strong>候选名单 · {rows.length}只</strong><span>保留原始排名；排序分不是胜率</span></div>
      <div className="platform-signal-grid">{rows.slice(0,limit).map(row => <button type="button" key={row.ts_code} className="platform-signal-card card" onClick={() => setSelected(row)}>
        <div className="platform-signal-title"><span className="platform-rank">#{row.rank}</span><div><h3>{row.name || row.ts_code}</h3><small>{row.ts_code}</small></div><span className="platform-score">{fixed(row.rank_score,4)}<small>排序分</small></span></div>
        <p>{row.cash_hit?'双上五信号 · 现金价值门槛通过 · 市场过滤通过':'已注册条件树入选，点击查看因子明细'}</p>
        <div className="platform-signal-values"><span>收盘<strong>{fixed(row.close)}</strong></span><span>当日涨跌<strong className={row.change_pct>=0?'is-up':'is-down'}>{fixed(row.change_pct)}%</strong></span><span>技术分<strong>{fixed(row.technical_score ?? row.entry_score)}</strong></span></div>
      </button>)}</div>
      {!rows.length && <div className="quant-empty-state card"><h3>{report.metadata.market_allowed?'该日期没有符合全部条件的候选':'市场门槛未通过，不新增开仓'}</h3><p>这是完整任务的计算结果，不是数据加载失败。</p></div>}
      {rows.length>limit && <button className="platform-secondary" onClick={() => setLimit(x => x+30)}>继续显示30只</button>}
    </> : <div className="quant-empty-state card"><h3>选择策略版本与信号日期</h3><p>运行后展示真实结果；历史查询只做研究，不回填模拟账户订单。</p></div>}
    <details className="platform-rule-details"><summary>查看策略规则与版本</summary><StrategyDefinition definition={catalog.definitions.find(x => x.id===strategy)} onCreated={catalog.reload} /></details>
    {selected && <PlatformSignalDetail row={selected} runId={job.run.run_id} onClose={() => setSelected(null)} />}
  </div>;
}
