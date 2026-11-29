import React, { useEffect, useRef, useState } from 'react';
import { apiRequest } from '../api';
import RecommendationCard from './recommendations/RecommendationCard';
import RecommendationDetail, {tabKey} from './recommendations/RecommendationDetail';
import HistoryRecords from './recommendations/HistoryRecords';
import {dateTime,updatePickLocation,usePickLocation} from './recommendations/location';
import './dailyPicks.css';

const TABS=[['today','当日推荐'],['history','历史追踪']];
const syncLabels={complete:'行情已更新',partial:'部分行情缺失',failed:'行情更新失败',syncing:'行情更新中',empty:'暂无跟踪标的',not_started:'尚未更新行情'};
export default function DailyPicks(){
  const location=usePickLocation();
  const [data,setData]=useState(null),[error,setError]=useState(''),[busy,setBusy]=useState(false),[refreshKey,refresh]=useState(0),[checked,setChecked]=useState('');
  const listPosition=useRef(0);
  useEffect(()=>{
    const controller=new AbortController();
    async function load(){
      setBusy(true);
      try{
        const [rawLatest,sync]=await Promise.all(['/latest','/status'].map(path=>apiRequest('/api/daily-picks'+path,{signal:controller.signal})));
        if(!controller.signal.aborted){setData({latest:rawLatest?.data===null?null:rawLatest,sync});setChecked(new Date().toISOString());setError('');}
      }catch(err){if(!controller.signal.aborted)setError(err.message);}
      finally{if(!controller.signal.aborted)setBusy(false);}
    }
    load();const timer=setInterval(load,60000);return()=>{controller.abort();clearInterval(timer);};
  },[refreshKey]);
  const report=data?.latest;
  const changeTab=tab=>updatePickLocation({picks:tab,report:null,pick:null,view:null});
  const open=(reportId,pickId,view='chart')=>{
    listPosition.current=window.scrollY;updatePickLocation({picks:location.tab,report:reportId,pick:pickId||null,view});
    window.scrollTo?.({top:0,behavior:'instant'});
  };
  const back=()=>{updatePickLocation({report:null,pick:null,view:null});requestAnimationFrame(()=>window.scrollTo?.({top:listPosition.current,behavior:'instant'}));};
  return <div className="picks-page" aria-label="每日推荐">
    <header className="picks-page-heading"><div><span className="picks-eyebrow">主板与 ETF · 5–20 交易日波段</span><h2>每日推荐</h2><p>先看理由与风险，再查看图表和后续表现。</p></div>
      <button type="button" className="picks-secondary-button" disabled={busy} aria-busy={busy} onClick={()=>refresh(n=>n+1)}>{busy&&data?'读取中…':'刷新页面'}</button></header>
    <nav className="picks-tabs" role="tablist" aria-label="推荐页面视图">{TABS.map(([id,label])=><button type="button" role="tab" key={id} id={`picks-tab-${id}`} aria-controls="picks-content"
      aria-selected={location.tab===id} tabIndex={location.tab===id?0:-1} onClick={()=>changeTab(id)} onKeyDown={e=>tabKey(e,TABS,location.tab,changeTab)}>{label}</button>)}</nav>
    {error&&<p className="card picks-warning" role="alert">推荐读取失败：{error}{data?'。保留上次读取内容，请核对日期。':''}</p>}
    {!data&&!error&&<p role="status">正在读取推荐账本…</p>}
    {data&&<>
      {!location.report&&<div className="picks-task-summary" role="status"><div>
        <strong>{report?report.status==='blocked'?'数据受阻':`最近一期 ${report.report_date} · ${report.candidates.length} 只`:'等待首次推荐'}</strong>
        <span>计划：交易日 20:30（北京时间）· 每日最多 3 只</span>
        <span>{report?`实际发布 ${dateTime(report.published_at)} · 行情 ${report.market_as_of}`:'尚无实际发布记录，计划时间不代表任务已经运行。'}</span></div>
        <details><summary>数据与运行信息</summary><p>{syncLabels[data.sync.status]||'跟踪状态未知'} · 最近行情检查 {dateTime(data.sync.checked_at)}</p>
          <p>页面读取 {dateTime(checked)}；刷新页面只读取已保存结果，不生成研究。</p>
          {data.sync.expected_through&&<p>应有行情日 {data.sync.expected_through}</p>}{data.sync.message&&<p>{data.sync.message}</p>}
          {data.sync.errors?.map((message,i)=><p className="picks-warning" key={i}>{message}</p>)}</details></div>}
      <section id="picks-content" role="tabpanel" aria-labelledby={`picks-tab-${location.tab}`} className="picks-content">
        {location.report?<RecommendationDetail location={location} initialReport={report} refreshKey={refreshKey} onBack={back}/>:
          location.tab==='history'?<HistoryRecords location={location} refreshKey={refreshKey} onOpen={row=>open(row.report_id,row.ts_code?row.id:null)}/>:
          !report?<div className="card picks-empty"><h3>首份正式研究尚未发布</h3><p>发布后，这里会展示候选、参与前提与关键风险。没有合适标的时也会保留当天判断。</p>
            <button type="button" className="picks-secondary-button" onClick={()=>changeTab('history')}>查看历史记录</button></div>:<>
            <section className="picks-market-note" aria-label="本期市场判断"><p>{report.market_summary}</p>{report.limitations.map((note,i)=><p key={i} className="picks-warning">{note}</p>)}</section>
            {!report.candidates.length?<div className="card picks-empty"><h3>本期未推荐标的</h3><p>{report.status==='blocked'?'数据受阻，缺口见上方说明；未以旧数据代替本期研究。':'本期研究已完成，暂无符合条件的候选。空推荐已留档。'}</p></div>:
              <div className="picks-summary-grid">{report.candidates.map(pick=><RecommendationCard key={pick.id} pick={pick} onOpen={view=>open(report.id,pick.id,view)}/>)}</div>}
          </>}
      </section></>}
  </div>;
}
