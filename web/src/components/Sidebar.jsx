import React, { useEffect, useRef, useState } from 'react';

const Icons = {
  dashboard: <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/></svg>,
  research: <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>,
  news: <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M4 11a9 9 0 0 1 9 9"/><path d="M4 4a16 16 0 0 1 16 16"/><circle cx="5" cy="19" r="1"/></svg>,
  record: <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/></svg>,
  review: <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>,
  portfolio: <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="2" y="7" width="20" height="14" rx="2" ry="2"/><path d="M16 21V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v16"/></svg>,
  calibration: <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 20V10"/><path d="M18 20V4"/><path d="M6 20v-4"/></svg>,
  screen: <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polygon points="22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3"/></svg>,
  quantOverview: <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M4 19V9"/><path d="M10 19V5"/><path d="M16 19v-7"/><path d="M22 19V3"/></svg>,
  quantBacktest: <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polyline points="3 17 9 11 13 15 21 7"/><polyline points="14 7 21 7 21 14"/></svg>,
  quantScreen: <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/><path d="M8 11h6M11 8v6"/></svg>,
  quantStock: <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M4 20V10M10 20V4M16 20v-8M22 20V7"/><path d="m3 8 6-5 7 6 6-4"/></svg>,
};

const NAV_ITEMS = [
  { id: 'dashboard', label: '仪表盘', icon: 'dashboard', section: '概览' },
  { id: 'long-term-investing', label: '投资总览', icon: 'quantOverview', section: '长期投资策略' },
  { id: 'research', label: '个股分析', icon: 'research', section: '分析' },
  { id: 'daily-picks', label: '每日推荐', icon: 'quantScreen', section: '分析' },
  { id: 'news', label: '信息总览', icon: 'news', section: '分析' },
  { id: 'record', label: '记判断', icon: 'record', section: '操作' },
  { id: 'review', label: '复盘中心', icon: 'review', section: '操作' },
  { id: 'portfolio', label: '历史持仓看板', icon: 'portfolio', section: '操作' },
  { id: 'screen', label: '选股', icon: 'screen', section: '操作' },
  { id: 'calibration', label: '校准报告', icon: 'calibration', section: '提升' },
  { id: 'quant-overview', label: '系统概览', icon: 'quantOverview', section: '量化交易系统' },
  { id: 'quant-backtest', label: '策略回测', icon: 'quantBacktest', section: '量化交易系统' },
  { id: 'quant-screen', label: '策略选股', icon: 'quantScreen', section: '量化交易系统' },
  { id: 'quant-stock', label: '单股对比', icon: 'quantStock', section: '量化交易系统' },
  { id: 'paper-holdings', label: '模拟持仓', icon: 'portfolio', section: '量化交易系统' },
];

export default function Sidebar({ activePage, onNavigate }) {
  const [moreOpen,setMoreOpen]=useState(false);
  const panel=useRef(null),opener=useRef(null);
  const mobileLabels={'dashboard':'总览','daily-picks':'推荐','long-term-investing':'持仓'};
  const common=Object.entries(mobileLabels).map(([id,label])=>[id,label,NAV_ITEMS.find(item=>item.id===id).icon]);
  useEffect(()=>{
    if(!moreOpen)return undefined;
    const previous=document.activeElement,oldOverflow=document.body.style.overflow;
    document.body.style.overflow='hidden';panel.current?.querySelector('button')?.focus();
    return()=>{document.body.style.overflow=oldOverflow;previous?.focus();};
  },[moreOpen]);
  const navigate=id=>{setMoreOpen(false);onNavigate(id);};
  const trap=event=>{
    if(event.key==='Escape'){setMoreOpen(false);return;}
    if(event.key!=='Tab')return;
    const buttons=panel.current?.querySelectorAll('button'),first=buttons?.[0],last=buttons?.[buttons.length-1];
    if(event.shiftKey&&document.activeElement===first){event.preventDefault();last?.focus();}
    else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first?.focus();}
  };
  const sections = {};
  NAV_ITEMS.forEach(item => {
    if (!sections[item.section]) sections[item.section] = [];
    sections[item.section].push(item);
  });

  return (
    <><aside className="sidebar">
      <div className="sidebar-brand">
        <h1>PrivateFinanceExpert</h1>
        <span>AI 投资分析系统</span>
      </div>
      <nav className="sidebar-nav">
        {Object.entries(sections).map(([section, items]) => (
          <React.Fragment key={section}>
            <div className="nav-section-label">{section}</div>
            {items.map(item => (
              <div key={item.id}
                role="button" tabIndex={0} aria-label={item.label} aria-current={activePage === item.id ? 'page' : undefined}
                className={`nav-item ${activePage === item.id ? 'active' : ''}`}
                onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onNavigate(item.id); } }}
                onClick={() => onNavigate(item.id)}>
                {Icons[item.icon]}
                <span>{item.label}</span>
              </div>
            ))}
          </React.Fragment>
        ))}
      </nav>
      <div className="sidebar-footer">v0.3.0 · 2026-06-28</div>
    </aside>
    <nav className="mobile-navigation" aria-label="常用导航">
      {common.map(([id,label,icon])=><button type="button" key={id} aria-current={activePage===id?'page':undefined} onClick={()=>navigate(id)}>{Icons[icon]}<span>{label}</span></button>)}
      <button type="button" ref={opener} aria-expanded={moreOpen} aria-controls="finance-all-tools" onClick={()=>setMoreOpen(true)}>
        <svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5" cy="12" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="19" cy="12" r="2"/></svg><span>更多</span></button>
    </nav>
    {moreOpen&&<div className="mobile-tools-backdrop" onClick={event=>{if(event.target===event.currentTarget)setMoreOpen(false);}}>
      <section ref={panel} id="finance-all-tools" className="mobile-tools" role="dialog" aria-modal="true" aria-label="全部功能" onKeyDown={trap}>
        <header><h2>全部功能</h2><button type="button" onClick={()=>setMoreOpen(false)} aria-label="关闭全部功能">关闭</button></header>
        {Object.entries(sections).map(([section,items])=><section key={section}><h3>{section}</h3><div>{items.map(item=><button type="button" key={item.id}
          aria-current={activePage===item.id?'page':undefined} onClick={()=>navigate(item.id)}>{Icons[item.icon]}<span>{item.label}</span></button>)}</div></section>)}
      </section>
    </div>}</>
  );
}
