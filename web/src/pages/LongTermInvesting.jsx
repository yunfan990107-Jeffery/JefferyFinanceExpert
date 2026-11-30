import React, { useEffect, useRef, useState } from 'react';
import { apiRequest } from '../api';
import AllocationPanel from './longTerm/AllocationPanel';
import InvestmentTrend from './longTerm/InvestmentTrend';
import { InvestmentRecords, InvestmentManager } from './longTerm/InvestmentManager';
import { ENDPOINT, InvestmentEditor, SnapshotHistory, money, pct } from './longTerm/InvestmentLedger';
import './longTerm/longTerm.css';

const TABS = [['overview','投资总览'],['activity','投资记录']];
const TAB_ICONS = {
  overview:'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  activity:'M4 6h16v15H4z M4 10h16 M8 3v5 M16 3v5 M8 15h3 M14 15h2',
};
const RECORDS_STORAGE_KEY = 'long-term-investment-records-view';
const timeFormat = new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Hong_Kong',hour:'2-digit',minute:'2-digit'});

function initialTab() {
  const view = new URLSearchParams(window.location.search).get('invest');
  return view==='research' || TABS.some(([id])=>id===view) ? view : 'overview';
}

function initialRecordsView() {
  try {
    const {month,filter} = JSON.parse(sessionStorage.getItem(RECORDS_STORAGE_KEY) || '{}');
    return {month:/^\d{4}-(0[1-9]|1[0-2])$/.test(month) ? month : null,
      filter:['actual','plan','all'].includes(filter) ? filter : 'actual'};
  } catch {
    return {month:null,filter:'actual'};
  }
}

const PERFORMANCE_CHARTS = {
  gain:{name:'收益金额', label:'投资净增值曲线', series:[['净增值', row=>row.gain]]},
  rate:{name:'累计收益率曲线', label:'按累计净投入计算的收益率曲线', unit:'percent', series:[['累计收益率', cumulativeReturn]]},
  capital:{name:'资产与本金', label:'真实市值与本金曲线', series:[['组合市值', row=>row.value],['累计净投入', row=>row.principal]]},
};

function cumulativeReturn({ gain, principal }) {
  return principal>0 ? gain/principal : null;
}

function Metric({ label, value, detail, sign }) {
  return <div className="lt-metric"><span>{label}</span>
    <strong className={sign > 0 ? 'lt-positive' : sign < 0 ? 'lt-negative' : ''}>{value}</strong><small>{detail}</small></div>;
}

function AccountObservations({ observations }) {
  return <details className="lt-execution-check lt-account-observations">
    <summary>已披露账户盈亏 · 原账户累计口径</summary>
    <ul className="lt-summary-list">{observations.map(item=><li key={`${item.asset}:${item.date}`}>
      <div><strong>{item.label}</strong><small>{item.date}</small></div>
      <b className={item.amount<0 ? 'lt-negative' : item.amount>0 ? 'lt-positive' : ''}>{money(item.amount)}</b>
    </li>)}</ul>
    <p className="lt-helper">各账户的持仓累计盈亏，起点可能不同，未合并为组合跟踪收益。</p>
  </details>;
}

function LegacyBonusRecords({ data, refresh }) {
  const [pending,setPending] = useState(null);
  const [error,setError] = useState('');
  const managed = new Set((data.manager?.calendar ?? []).filter(event=>event.type==='release').map(event=>event.id.split(':')[1]));
  const batches = (data.bonus_batches ?? []).filter(item=>item.complete || !managed.has(item.id));
  if (!batches.length) return null;
  const setBatch = async (item, complete) => {
    setPending({...item,complete});
    setError('');
    try {
      await apiRequest(ENDPOINT+'/flows/'+item.id+'/batches/'+item.batch,{
        method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({complete}),
      });
      await refresh();
    } catch (failure) {
      setError(failure.message);
    } finally {
      setPending(null);
    }
  };
  return <details className="lt-card lt-execution-check">
    <summary>原有奖金批次记录</summary>
    <p className="lt-helper">这里保留旧计划的人工勾选记录。新计划的预留和成交在上方查询。</p>
    {batches.map(item=><label className="lt-batch" key={`${item.id}:${item.batch}`}>
      <input type="checkbox" disabled={pending!==null}
        checked={pending?.id===item.id && pending.batch===item.batch ? pending.complete : item.complete}
        onChange={e=>setBatch(item,e.target.checked)}/>
      <span>第 {item.batch} 批</span><small>{item.due}</small></label>)}
    {error && <p className="lt-warning" role="alert">{error}</p>}
  </details>;
}

function Performance({ data, open }) {
  const [range,setRange] = useState('all');
  const [mode,setMode] = useState('gain');
  const latest = data.timeline.at(-1)?.date;
  const days = range==='3m' ? 92 : 366;
  const cutoff = latest ? new Date(Date.parse(latest+'T00:00:00Z')-days*86400000).toISOString().slice(0,10) : '';
  const points = range==='all' ? data.timeline : data.timeline.filter(row=>row.date>=cutoff);
  const chart = PERFORMANCE_CHARTS[mode];
  const series = chart.series.map(([label, read])=>({label, values:points.map(read)}));
  const canPlot = points.length>=2 && series.every(item=>item.values.every(Number.isFinite));
  const observations = data.manager?.observations ?? [];
  const valuations = data.known_asset_valuations ?? {...data.asset_valuations, ...(data.strategy_valuation && {strategy:data.strategy_valuation})};
  const known = Object.values(valuations).reduce((sum,item)=>sum+item.value,0);
  const { gain, xirr, start } = data.summary;
  const cumulative = cumulativeReturn(data.summary);
  return <section className="lt-card lt-performance" aria-labelledby="lt-performance-title">
    <div className="lt-card-head"><div><h2 id="lt-performance-title">收益走势</h2>
      <p>{start ? `实盘跟踪 · 起点 ${start}` : '按真实估值和出入金计算'}</p></div>
      {data.timeline.length>=2 && <div className="lt-range" aria-label="收益曲线时间范围">{[['3m','近3个月'],['1y','近1年'],['all','全部']].map(([id,label])=>
        <button type="button" key={id} aria-pressed={range===id} onClick={()=>setRange(id)}>{label}</button>)}</div>}</div>
    <div className="lt-metric-grid lt-performance-metrics">
      <Metric label="净增值" value={money(gain)} detail="市值减累计净投入" sign={gain}/>
      <Metric label="累计收益率" value={cumulative==null ? '—' : pct(cumulative*100)} detail="净增值 ÷ 累计净投入" sign={cumulative}/>
      <Metric label="资金加权年化" value={xirr==null ? '—' : pct(xirr*100)}
        detail={xirr==null ? '待满足计算条件' : '计入每笔资金的金额和日期'} sign={xirr}/>
    </div>
    {points.length<2 && <div className="lt-chart-empty lt-performance-empty">
      <svg viewBox="0 0 40 40" width="40" height="40" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
        <rect x="5" y="5" width="30" height="30" rx="7"/><path d="M12 26V15m8 11V11m8 15v-8"/></svg>
      <strong>{data.timeline.length<2 ? '收益曲线待积累' : '所选时间范围内的快照不足'}</strong>
      {data.timeline.length<2 ? <>
        <div className="lt-tracking-progress"><span>完整估值记录</span><strong>{data.snapshots.length} / 2</strong></div>
        <p>{data.snapshots.length ? '已有跟踪起点，再记录另一天的完整估值，并核对期间出入金，即可绘制曲线。' :
          '先补齐同一天全部账户的估值，建立跟踪起点；有两份不同日期的可比记录后，即可绘制真实收益曲线。'}</p>
        {Object.keys(valuations).length>0 && gain==null && <small>已录入估值合计 {money(known)}，尚未作为收益起点。</small>}
        <button type="button" className="lt-btn lt-secondary" onClick={()=>open({type:'snapshot'})}>记录完整估值</button>
      </> : <button type="button" className="lt-btn lt-secondary" onClick={()=>setRange('all')}>查看全部日期</button>}
    </div>}
    {points.length>=2 && <>
      <div className="lt-range" aria-label="实盘曲线指标">{Object.entries(PERFORMANCE_CHARTS).map(([id, item])=>
        <button type="button" key={id} aria-pressed={mode===id} onClick={()=>setMode(id)}>{item.name}</button>)}</div>
      {canPlot ? <InvestmentTrend key={mode} dates={points.map(row=>row.date)} series={series} unit={chart.unit} label={chart.label}/> :
        <p className="lt-empty">该区间有日期的累计净投入为零或负数，无法计算完整的累计收益率曲线。</p>}
    </>}
    {gain!=null && <details className="lt-execution-check lt-return-method">
      <summary>查看本金和收益口径</summary>
      <p>组合市值 {money(data.summary.value)} · 累计净投入 {money(data.summary.principal)}。</p>
      <p>首份快照的市值作为期初本金，之后入金增加本金、出金减少本金。组合内部交易体现在市值变化。</p>
    </details>}
    {xirr==null && start && data.summary.xirr_note && <p className="lt-helper">{data.summary.xirr_note}</p>}
    {data.timeline.length<2 && observations.length>0 && <AccountObservations observations={observations}/>}
    {data.summary.unreflected_flows>0 && <p className="lt-warning">
      有 {data.summary.unreflected_flows} 笔资金流水晚于最新估值日，更新估值后计入收益。</p>}
  </section>;
}

function ResearchView() {
  const [data,setData] = useState(null);
  const [error,setError] = useState('');
  const [term,setTerm] = useState('full');
  const [start,setStart] = useState('');
  useEffect(()=>{
    let active = true;
    apiRequest(ENDPOINT+'/research').then(value=>{ if(active) setData(value); },
      failure=>{if(active) setError(failure.message);});
    return ()=>{active=false;};
  },[]);
  if (error) return <section className="lt-card"><p role="alert" className="lt-warning">{error}</p></section>;
  if (!data) return <section className="lt-card"><p role="status">正在载入历史回测…</p></section>;
  const windows = data.samples?.[term] ?? [];
  const sample = windows.find(item=>item.start===start) ?? windows.at(-1);
  const records = sample?.records ?? data.records;
  return <div className="lt-research">
    <div className="lt-research-callout"><span className="lt-badge">研究数据</span><strong>2010–2026 年逐年起点回测</strong>
      <span>50 万元模拟起步，策略一长样本按历史平均年化估算。金额与收益独立于真实账本。</span></div>
    {data.current_hstech && <section className="lt-card" aria-label="当前恒科方案历史模拟">
      <div className="lt-card-head"><div><h2>当前方案 · 核心货基15%＋恒科5%</h2>
        <p>{data.current_hstech.start} 至 {data.current_hstech.end} · 人民币 · 同额入金对照</p></div><span className="lt-badge">历史模拟</span></div>
      <InvestmentTrend unit="multiple" label="当前恒科方案历史净值曲线" dates={data.current_hstech.records[0].path.date}
        series={data.current_hstech.records.map(row=>({label:row.name,values:row.path.nav}))}/>
      <div className="lt-table-wrap"><table className="lt-table"><thead><tr><th>方案</th><th>累计本金</th><th>增值</th><th>资金加权年化</th><th>夏普</th><th>最大回撤</th></tr></thead>
        <tbody>{data.current_hstech.records.map(row=><tr key={row.name}><td>{row.name}</td><td>{money(row.principal)}</td><td>{money(row.gain)}</td>
          <td>{pct(row.mwr*100)}</td><td>{row.sharpe.toFixed(3)}</td><td>{pct(row.mdd*100)}</td></tr>)}</tbody></table></div>
      <p className="lt-scope-note">估值周频、阈值为样本内研究；长电工行沿用旧建仓日程，策略一为D23回测代理。5%是目标、曾漂移至约8.8%。这些结果不是实盘收益或未来预期。</p>
    </section>}
    <p className="lt-scope-note">以下归档回测采用原中港 20% 新增资金限制及原货基20%、无恒科的配置。当前执行规则已取消整组门槛，改为各资产独立控制；这里保留旧规则结果供参考。</p>
    <div className="lt-metric-grid">{data.cohorts.map(row=><Metric key={row.label} label={row.label+'资金加权年化'}
      value={pct(row.mwr*100)} detail={row.count+' 个起点中位数'}/>)}
      <Metric label="完整十六年资金加权年化" value={pct(data.records[0].mwr*100)} detail={data.start+' 至 '+data.end}/>
      <Metric label="十年 D23 日度复核" value={pct(data.archive.mwr*100)} detail="资金加权年化 · 单一窗口"/></div>
    <section className="lt-card"><div className="lt-card-head"><div><h2>历史模拟对照</h2>
      <p>{sample ? `${sample.start} 至 ${sample.end} · 人民币 · 固定期限样本` : `${data.start} 至 ${data.end} · 人民币 · 净值曲线剔除入金影响`}</p></div></div>
      {data.samples && <div className="lt-research-controls">
        <label className="lt-field">回测期限<select value={term} onChange={event=>{setTerm(event.target.value);setStart('');}}>
          <option value="full">完整区间</option><option value="5">固定五年</option><option value="10">固定十年</option>
        </select></label>
        {sample && <label className="lt-field">样本起止日期<select value={sample.start} onChange={event=>setStart(event.target.value)}>
          {windows.map(item=><option key={item.start} value={item.start}>{item.start} 至 {item.end}</option>)}
        </select></label>}
      </div>}
      {sample ? <p className="lt-helper">固定期限样本展示归档指标。净值曲线可切回完整区间查看。</p> :
        <InvestmentTrend unit="multiple" label="历史回测净值曲线" dates={data.records[0].path.date} series={data.records.map(row=>({label:row.name,values:row.path.nav}))}/>}
      <div className="lt-table-wrap"><table className="lt-table">
        <thead><tr><th>方案</th><th>累计本金</th><th>净增值</th><th>资金加权年化</th><th>最大回撤</th><th>夏普</th></tr></thead>
        <tbody>{records.map(row=><tr key={row.name}><td>{row.name}</td><td>{money(row.principal)}</td><td>{money(row.gain)}</td>
          <td>{pct(row.mwr*100)}</td><td>{pct(row.mdd*100)}</td><td>{row.sharpe.toFixed(2)}</td></tr>)}</tbody>
      </table></div></section>
  </div>;
}

export default function LongTermInvesting() {
  const [data,setData] = useState(null);
  const [tab,setTab] = useState(initialTab);
  const [recordView,setRecordView] = useState(initialRecordsView);
  const [editor,setEditor] = useState(null);
  const [error,setError] = useState('');
  const [notice,setNotice] = useState('');
  const [updating,setUpdating] = useState(null);
  const [retryAction,setRetryAction] = useState('read');
  const [refreshedAt,setRefreshedAt] = useState('');
  const header = useRef(null);
  const requestLedger = React.useCallback(async (action = 'read') => {
    setError('');
    setUpdating(action);
    try {
      const suffix = action === 'valuation' ? '/manager/valuation/refresh' : '/manager/refresh';
      const next = action === 'read' ? await apiRequest(ENDPOINT) :
        await apiRequest(ENDPOINT + suffix, {method:'POST'});
      setData(next);
      if (action === 'plan') setRefreshedAt(timeFormat.format(new Date()));
    } catch (failure) {
      setRetryAction(action);
      setError(failure.message);
    } finally {
      setUpdating(null);
    }
  }, []);
  const refresh = () => requestLedger();
  useEffect(()=>{ requestLedger(); },[requestLedger]);
  useEffect(()=>{
    const restoreTab = () => setTab(initialTab());
    window.addEventListener('popstate',restoreTab);
    return () => window.removeEventListener('popstate',restoreTab);
  },[]);
  useEffect(()=>{
    try { sessionStorage.setItem(RECORDS_STORAGE_KEY,JSON.stringify(recordView)); } catch { /* The current session can still navigate. */ }
  },[recordView]);
  const snapshot = data?.snapshots.at(-1);
  const open = item => {setNotice('');setEditor(item);};
  const navigate = next => {
    const url = new URL(window.location.href);
    url.searchParams.set('invest',next);
    if (url.href !== window.location.href) window.history.pushState(window.history.state,'',url);
    setTab(next);
    header.current?.scrollIntoView?.({block:'start'});
  };
  return <div className="lt-page">
    <header className="lt-workbench-head" ref={header}><h1>长期投资策略</h1><span>人民币账本</span></header>
    {error && <div className="lt-warning lt-error-bar" role="alert"><span>{error}</span>
      <button className="lt-link" disabled={updating!==null} onClick={()=>requestLedger(retryAction)}>重试</button></div>}
    {notice && <p className="lt-success" role="status">{notice}</p>}
    {!data && !error && <div className="lt-card" role="status">正在载入投资账本…</div>}
    {data && <>
      <nav className="lt-tabs" aria-label="长期投资页面视图">{TABS.map(([id,label])=>
        <button type="button" key={id} aria-current={tab===id || (tab==='research' && id==='overview') ? 'page' : undefined} onClick={()=>navigate(id)}>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={TAB_ICONS[id]}/></svg>
          {label}
        </button>)}</nav>
      {tab==='overview' && <>
        <AllocationPanel data={data} snapshot={snapshot} open={open} showResearch={()=>navigate('research')}/>
        {data.manager && <InvestmentManager data={data} refresh={()=>requestLedger('plan')}
          refreshValuation={()=>requestLedger('valuation')} updating={updating} refreshedAt={refreshedAt}/>}
        <details className="lt-card lt-execution-check lt-estimate-history"><summary>完整估值记录与独立应急金</summary>
          <SnapshotHistory data={data} open={open} refresh={refresh}/>
          <p className="lt-helper">独立应急金：{snapshot ? money(snapshot.reserve) : '等待确认余额'}，独立于长期组合权重和收益。</p>
        </details>
        <Performance data={data} open={open}/>
      </>}
      {tab==='activity' && <>
        <InvestmentRecords data={data} open={open} refresh={refresh} month={recordView.month ?? data.today.slice(0,7)}
          setMonth={month=>setRecordView(view=>({...view,month}))} filter={recordView.filter}
          setFilter={filter=>setRecordView(view=>({...view,filter}))}/>
        <LegacyBonusRecords data={data} refresh={refresh}/>
      </>}
      {tab==='research' && <>
        <div className="lt-card lt-research-header"><h2>策略研究</h2>
          <button type="button" className="lt-btn lt-secondary" onClick={()=>navigate('overview')}>回到投资总览</button></div>
        <ResearchView/>
      </>}
      {editor && <InvestmentEditor editor={editor} data={data} close={()=>setEditor(null)}
        saved={async ()=>{setEditor(null);setNotice('记录已保存。');await requestLedger('plan');}}/>}
    </>}
  </div>;
}
