import React, { useEffect, useState } from 'react';
import { apiRequest } from '../../api';
import RecommendationCard from './RecommendationCard';
import RecommendationCharts from './RecommendationCharts';
import PerformancePanel from './PerformancePanel';
import { dateTime,updatePickLocation } from './location';

const VIEWS=[['chart','K线与指标'],['research','研究依据'],['performance','后续表现']];
export function tabKey(event, items, value, select) {
  const i=items.findIndex(([id])=>id===value), key=event.key;
  const next=key==='ArrowRight'?(i+1)%items.length:key==='ArrowLeft'?(i-1+items.length)%items.length:key==='Home'?0:key==='End'?items.length-1:null;
  if(next===null)return;
  event.preventDefault();select(items[next][0]);
  event.currentTarget.parentElement.querySelectorAll('[role="tab"]')[next]?.focus();
}
export default function RecommendationDetail({ location, initialReport, onBack, refreshKey }) {
  const [report,setReport]=useState(initialReport?.id===location.report?initialReport:null);
  const [versions,setVersions]=useState([]), [error,setError]=useState('');
  useEffect(()=>{
    const controller=new AbortController();setError('');
    if(initialReport?.id!==location.report)setReport(null);
    const load=async()=>{
      try {
        const [result,history]=await Promise.all([
          initialReport?.id===location.report?Promise.resolve(initialReport):apiRequest(`/api/daily-picks/reports/${encodeURIComponent(location.report)}`,{signal:controller.signal}),
          apiRequest(`/api/daily-picks/reports/${encodeURIComponent(location.report)}/versions`,{signal:controller.signal}),
        ]);
        if(!controller.signal.aborted){setReport(result);setVersions(history);}
      }catch(err){if(!controller.signal.aborted)setError(err.message);}
    };load();return()=>controller.abort();
  },[location.report,initialReport,refreshKey]);
  const pick=report?.candidates.find(p=>p.id===location.pick) || (!location.pick?report?.candidates[0]:null);
  const changeView=view=>updatePickLocation({view},true);
  return <section className="picks-detail" aria-label="推荐详情">
    <button type="button" className="picks-back" aria-label={location.tab==='history'?'返回历史记录':'返回当日推荐'} onClick={onBack}><span aria-hidden="true">← </span>{location.tab==='history'?'返回历史记录':'返回当日推荐'}</button>
    {error&&<p className="card picks-warning" role="alert">详情读取失败：{error}</p>}
    {!report&&!error&&<p role="status">正在读取原始推荐…</p>}
    {report&&<><header className="picks-detail-heading"><div><span className="picks-eyebrow">{report.report_date} 的观察建议 · {report.status==='blocked'?'数据受阻':'研究已发布'}</span>
      <h3>{pick?`${pick.name} · ${pick.ts_code}`:'本期未推荐标的'}</h3>
      <p>发布 {dateTime(report.published_at)} · 参考行情 {report.market_as_of} · 当前版本 {report.revision}</p></div>
      {versions.length>1&&<label className="picks-version">原始与修订<select aria-label="推荐版本" value={report.id} onChange={e=>{
        const version=versions.find(v=>v.id===e.target.value),same=version?.candidates.find(p=>p.ts_code===pick?.ts_code)||version?.candidates[0];
        updatePickLocation({report:e.target.value,pick:same?.id||null});
      }}>{versions.map(v=><option key={v.id} value={v.id}>版本 {v.revision} · {dateTime(v.published_at)}</option>)}</select></label>}
    </header>
    {!pick?<div className="card picks-empty"><h3>{location.pick&&report.candidates.length?'未找到这条推荐':'本期未推荐标的'}</h3><p>{report.market_summary}</p>
      {report.limitations.map((message,i)=><p className="picks-warning" key={i}>{message}</p>)}</div>:<>
      {report.candidates.length>1&&<div className="picks-stock-tabs" aria-label="本期其他候选">{report.candidates.map(p=><button type="button" key={p.id} aria-pressed={p.id===pick.id}
        onClick={()=>updatePickLocation({pick:p.id},true)}>{p.name}<small>{p.ts_code}</small></button>)}</div>}
      <nav className="picks-tabs picks-detail-tabs" role="tablist" aria-label="推荐详情视图">{VIEWS.map(([id,label])=><button type="button" role="tab" id={`picks-detail-tab-${id}`}
        key={id} aria-selected={location.view===id} tabIndex={location.view===id?0:-1} aria-controls="picks-detail-content" onClick={()=>changeView(id)} onKeyDown={e=>tabKey(e,VIEWS,location.view,changeView)}>{label}</button>)}</nav>
      <div role="tabpanel" id="picks-detail-content" aria-labelledby={`picks-detail-tab-${location.view}`}>
        {location.view==='chart'?<RecommendationCharts pick={pick}/>:location.view==='research'?<RecommendationCard pick={pick} full/>:<PerformancePanel pick={pick} refreshKey={refreshKey}/>}
      </div><p className="picks-muted">观察建议不等于实际持仓；入场条件未自动核验。价格表现不代表真实成交收益。</p>
    </>}</>}
  </section>;
}
