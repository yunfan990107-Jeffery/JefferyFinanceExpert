import React from 'react';

const ICONS = {
  dashboard: '📊', research: '🔍', news: '📰', record: '✏️',
  review: '🔄', portfolio: '💼', calibration: '📏', screen: '🎯'
};

const NAV_ITEMS = [
  { id: 'dashboard', label: '仪表盘', icon: 'dashboard', section: '概览' },
  { id: 'research', label: '个股分析', icon: 'research', section: '分析' },
  { id: 'news', label: '信息总览', icon: 'news', section: '分析' },
  { id: 'record', label: '记判断', icon: 'record', section: '操作' },
  { id: 'review', label: '复盘中心', icon: 'review', section: '操作' },
  { id: 'portfolio', label: '持仓看板', icon: 'portfolio', section: '操作' },
  { id: 'screen', label: '选股', icon: 'screen', section: '操作' },
  { id: 'calibration', label: '校准报告', icon: 'calibration', section: '提升' },
];

export default function Sidebar({ activePage, onNavigate }) {
  const sections = {};
  NAV_ITEMS.forEach(item => {
    if (!sections[item.section]) sections[item.section] = [];
    sections[item.section].push(item);
  });

  return (
    <aside className="sidebar">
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
                className={`nav-item ${activePage === item.id ? 'active' : ''}`}
                onClick={() => onNavigate(item.id)}>
                <span>{ICONS[item.icon]}</span>
                <span>{item.label}</span>
              </div>
            ))}
          </React.Fragment>
        ))}
      </nav>
      <div className="sidebar-footer">v0.3.0 · 2026-06-28</div>
    </aside>
  );
}
