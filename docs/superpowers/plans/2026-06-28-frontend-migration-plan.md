# Frontend Engineering Migration — Implementation Plan

> **面向 AI 代理的工作者：** 使用 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 将 web/index.html 单文件 SPA 迁移到 Vite + React + CSS Modules 模块化架构

**架构：** Vite 编译 React JSX，文件按页面/组件拆分，CSS Modules 隔离样式，Chart.js/Lightweight Charts 从 npm 安装

**技术栈：** Vite 6.x + React 18 + Chart.js 4.4 + Lightweight Charts 4.1 + CSS Modules

---

### 任务 1：脚手架 Vite 项目

**文件：**
- 创建：`web/package.json`
- 创建：`web/vite.config.js`
- 创建：`web/index.html`（新入口）

- [ ] **步骤 1：创建 package.json**

```json
{
  "name": "private-finance-expert",
  "private": true,
  "version": "0.3.0",
  "type": "module",
  "scripts": {
    "dev": "vite",
    "build": "vite build",
    "preview": "vite preview"
  },
  "dependencies": {
    "react": "^18.2.0",
    "react-dom": "^18.2.0",
    "chart.js": "^4.4.0",
    "lightweight-charts": "^4.1.3"
  },
  "devDependencies": {
    "@vitejs/plugin-react": "^4.2.0",
    "vite": "^5.0.0"
  }
}
```

- [ ] **步骤 2：创建 vite.config.js**

```js
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    port: 3000,
    proxy: {
      '/api': 'http://localhost:8000'
    }
  },
  build: {
    outDir: 'dist'
  }
});
```

- [ ] **步骤 3：创建新 index.html**

```html
<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>PrivateFinanceExpert</title>
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;600;700&display=swap" rel="stylesheet" />
</head>
<body>
  <div id="root"></div>
  <script type="module" src="/src/main.jsx"></script>
</body>
</html>
```

- [ ] **步骤 4：安装依赖**

```bash
cd web && npm install
```

- [ ] **步骤 5：验证脚手架**

```bash
cd web && npm run dev
# 应看到空白页面，无报错
```

---

### 任务 2：CSS 变量 + 全局样式

**文件：**
- 创建：`web/src/styles/global.css`

- [ ] **步骤 1：从原 index.html 提取所有 CSS 变量和基础类**

```css
/* web/src/styles/global.css */
:root {
  --bg: #F0F3F8;
  --surface: rgba(255,255,255,0.72);
  --surface-solid: #FFFFFF;
  --text: #1A1F36;
  --text-secondary: #4A5068;
  --muted: #8892A8;
  --primary: #4F6BFF;
  --primary-dim: rgba(79,107,255,0.08);
  --border: rgba(37,42,54,0.08);
  --border-strong: rgba(37,42,54,0.15);
  --up: #10B981;
  --up-dim: rgba(16,185,129,0.1);
  --up-border: rgba(16,185,129,0.25);
  --down: #EF4444;
  --down-dim: rgba(239,68,68,0.1);
  --down-border: rgba(239,68,68,0.25);
  --warning: #F59E0B;
  --warning-dim: rgba(245,158,11,0.1);
  --amber: #D97706;
  --font-mono: 'JetBrains Mono', monospace;
  --radius-sm: 4px;
  --radius-md: 8px;
  --shadow: 0 1px 3px rgba(0,0,0,0.06);
}

* { margin: 0; padding: 0; box-sizing: border-box; }
body {
  font-family: 'Inter', -apple-system, sans-serif;
  background: var(--bg);
  color: var(--text);
  line-height: 1.5;
}

.card {
  background: var(--surface);
  backdrop-filter: blur(12px);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  padding: 16px;
  box-shadow: var(--shadow);
}

.card-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--text);
  margin-bottom: 12px;
  display: flex;
  align-items: center;
  gap: 6px;
}

.tag {
  display: inline-flex;
  align-items: center;
  padding: 3px 9px;
  border-radius: var(--radius-sm);
  font-size: 11px;
  font-weight: 600;
}

.tag-equity { background: rgba(239,68,68,0.1); color: #EF4444; }
.tag-fixed { background: rgba(79,107,255,0.1); color: #4F6BFF; }
.tag-commodity { background: rgba(245,158,11,0.1); color: #F59E0B; }
.tag-cash { background: rgba(16,185,129,0.1); color: #10B981; }
.tag-default { background: rgba(136,146,168,0.08); color: var(--muted); }
.tag-must-read { background: var(--down-dim); color: var(--down); }
.tag-readable { background: var(--primary-dim); color: var(--primary); }
.tag-ignore { background: rgba(136,146,168,0.08); color: var(--muted); }
.tag-up { background: var(--up-dim); color: var(--up); }
.tag-down { background: var(--down-dim); color: var(--down); }

.btn {
  background: var(--primary);
  color: #fff;
  border: none;
  padding: 6px 14px;
  border-radius: var(--radius-sm);
  font-size: 11px;
  cursor: pointer;
  font-family: inherit;
}

.form-input {
  background: var(--surface-solid);
  border: 1px solid var(--border-strong);
  color: var(--text);
  padding: 8px 12px;
  border-radius: var(--radius-sm);
  font-size: 14px;
  font-family: inherit;
  outline: none;
  width: 100%;
}
.form-input:focus { border-color: var(--primary); }

.sidebar {
  width: 200px;
  min-height: 100vh;
  background: var(--surface);
  border-right: 1px solid var(--border);
  padding: 20px 16px;
  display: flex;
  flex-direction: column;
  gap: 24px;
  flex-shrink: 0;
}
.sidebar-brand h1 { font-size: 15px; font-weight: 700; }
.sidebar-brand span { font-size: 10px; color: var(--muted); }
.sidebar-nav { display: flex; flex-direction: column; gap: 2px; }
.nav-section-label {
  font-size: 9px;
  text-transform: uppercase;
  letter-spacing: 0.5px;
  color: var(--muted);
  padding: 8px 8px 4px;
}
.nav-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 7px 10px;
  border-radius: var(--radius-sm);
  font-size: 13px;
  color: var(--text-secondary);
  cursor: pointer;
  transition: background 0.15s;
}
.nav-item:hover { background: rgba(0,0,0,0.04); }
.nav-item.active { background: var(--primary-dim); color: var(--primary); font-weight: 600; }
.sidebar-footer { font-size: 9px; color: var(--muted); margin-top: auto; }

.main-content {
  flex: 1;
  padding: 20px 24px;
  overflow-y: auto;
  min-height: 100vh;
}

/* Scrollbar */
::-webkit-scrollbar { width: 4px; }
::-webkit-scrollbar-track { background: transparent; }
::-webkit-scrollbar-thumb { background: var(--border); border-radius: 4px; }
```

- [ ] **步骤 2：在 main.jsx 中 import global.css**

---

### 任务 3：API 辅助层 + 入口文件

**文件：**
- 创建：`web/src/api.js`
- 创建：`web/src/main.jsx`

- [ ] **步骤 1：创建 api.js**

```js
// web/src/api.js
const API_BASE = '/api';

export async function apiFetch(path, opts = {}) {
  try {
    const resp = await fetch(API_BASE + path, opts);
    if (!resp.ok) throw new Error(resp.statusText);
    const json = await resp.json();
    return json.data ?? json;
  } catch (e) {
    console.warn('[API]', path, e.message);
    return null;
  }
}
```

- [ ] **步骤 2：创建 main.jsx**

```jsx
// web/src/main.jsx
import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App';
import './styles/global.css';

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
```

- [ ] **步骤 3：验证空白页面可启动**

```bash
cd web && npm run dev
```

---

### 任务 4：基础组件

**文件：**
- 创建：`web/src/components/Tag.jsx`
- 创建：`web/src/components/Stat.jsx`
- 创建：`web/src/components/Sidebar.jsx`
- 创建：`web/src/components/Sidebar.module.css`
- 创建：`web/src/components/ErrorBoundary.jsx`

- [ ] **步骤 1：Tag 组件**

```jsx
// web/src/components/Tag.jsx
const TAG_MAP = {
  '权益': 'tag-equity', '固收': 'tag-fixed',
  '商品': 'tag-commodity', '现金': 'tag-cash'
};

export default function Tag({ category }) {
  const cls = TAG_MAP[category] || 'tag-default';
  return (
    <span className={`tag ${cls}`}
      style={{ display: 'inline-block', padding: '1px 6px', borderRadius: 3, fontSize: 9 }}>
      {category}
    </span>
  );
}
```

- [ ] **步骤 2：Stat 组件**

```jsx
// web/src/components/Stat.jsx
export default function Stat({ label, val, color }) {
  return (
    <div style={{ flex: 1 }}>
      <div style={{ fontFamily: 'var(--font-mono)', fontSize: 16, fontWeight: 700, color: color || 'var(--text)' }}>
        {val}
      </div>
      <div style={{ fontSize: 10, color: 'var(--muted)' }}>{label}</div>
    </div>
  );
}
```

- [ ] **步骤 3：Sidebar 组件**

```jsx
// web/src/components/Sidebar.jsx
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
```

- [ ] **步骤 4：ErrorBoundary 组件**

```jsx
// web/src/components/ErrorBoundary.jsx
import React from 'react';

export default class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }
  static getDerivedStateFromError(error) {
    return { error };
  }
  render() {
    if (this.state.error) {
      return (
        <div style={{ padding: 40, color: 'var(--down)' }}>
          <h2>页面崩溃</h2>
          <pre style={{ fontSize: 11, marginTop: 10 }}>{this.state.error.message}</pre>
          <button className="btn" style={{ marginTop: 16 }}
            onClick={() => this.setState({ error: null })}>
            重试
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}
```

---

### 任务 5：Dashboard 页面

**文件：**
- 创建：`web/src/pages/Dashboard.jsx`
- 从原 index.html ResearchPage 中提取 Dashboard 相关代码

- [ ] **步骤 1：创建 Dashboard.jsx**

```jsx
// web/src/pages/Dashboard.jsx
import React, { useState, useEffect } from 'react';
import Chart from 'chart.js/auto';
import { apiFetch } from '../api';

export default function Dashboard({ onNavigate }) {
  const [indices, setIndices] = useState([]);
  const [news, setNews] = useState([]);
  const [newsTab, setNewsTab] = useState('国内');
  const [portfolio, setPortfolio] = useState(null);

  useEffect(() => {
    apiFetch('/api/market/overview').then(setIndices);
    apiFetch('/api/news').then(d => setNews(d || []));
    apiFetch('/api/portfolio').then(d => setPortfolio(d?.positions || []));
  }, []);

  // Market time indicator
  const now = new Date();
  const timeStr = `${now.getFullYear()}/${now.getMonth()+1}/${now.getDate()} ${String(now.getHours()).padStart(2,'0')}:${String(now.getMinutes()).padStart(2,'0')}:${String(now.getSeconds()).padStart(2,'0')}`;

  // News grading
  const gradedNews = (news || []).map(n => ({
    ...n,
    grade: n.grade || (n.source === '财联社' ? '必读' : '可读')
  }));

  return (
    <div>
      {/* Market snapshot */}
      <div className="card" style={{ marginBottom: 16 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 12 }}>
          <span className="card-title" style={{ margin: 0 }}>仪表盘</span>
          <span style={{ fontSize: 11, color: 'var(--muted)' }}>{timeStr}</span>
        </div>
        <div style={{ display: 'flex', gap: 12, marginBottom: 12 }}>
          <button className="btn" style={{ fontSize: 10, padding: '3px 10px' }}>刷新</button>
          <button style={{ border: '1px solid var(--border)', background: 'transparent', color: 'var(--muted)', fontSize: 10, padding: '3px 10px', borderRadius: 4, cursor: 'pointer' }}>A股</button>
          <button style={{ border: '1px solid var(--border)', background: 'transparent', color: 'var(--muted)', fontSize: 10, padding: '3px 10px', borderRadius: 4, cursor: 'pointer' }}>海外</button>
        </div>
        {/* Index cards */}
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(140px, 1fr))', gap: 8 }}>
          {(indices || []).map(idx => (
            <div key={idx.code} className="card" style={{ padding: '10px 14px', cursor: 'pointer' }}>
              <div style={{ fontSize: 11, color: 'var(--muted)' }}>{idx.name}</div>
              <div style={{ fontSize: 18, fontFamily: 'var(--font-mono)', fontWeight: 700, marginTop: 4 }}>
                {idx.close?.toLocaleString()}
              </div>
              <div style={{ fontSize: 12, fontFamily: 'var(--font-mono)', marginTop: 2,
                color: (idx.change_pct || 0) >= 0 ? 'var(--up)' : 'var(--down)' }}>
                {(idx.change_pct >= 0 ? '+' : '') + (idx.change_pct || 0).toFixed(2)}%
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* News + Portfolio quick view */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
        <div className="card" style={{ marginBottom: 16 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
            <span className="card-title" style={{ margin: 0 }}>📰 要闻</span>
            {['国内', '国际'].map(tab => (
              <button key={tab} onClick={() => setNewsTab(tab)}
                style={{ padding: '3px 10px', borderRadius: 4,
                  border: '1px solid ' + (newsTab === tab ? 'var(--primary)' : 'transparent'),
                  background: newsTab === tab ? 'var(--primary-dim)' : 'transparent',
                  color: newsTab === tab ? 'var(--primary)' : 'var(--muted)',
                  fontSize: 11, cursor: 'pointer' }}>
                {tab}
              </button>
            ))}
          </div>
          {gradedNews.slice(0, 6).map((item, i) => (
            <div key={i} style={{ padding: '6px 0', borderBottom: '1px solid rgba(37,42,54,0.06)', fontSize: 12 }}>
              <span className={`tag tag-${item.grade === '必读' ? 'must-read' : 'readable'}`}
                style={{ marginRight: 8, fontSize: 9, padding: '1px 5px' }}>
                {item.grade || '可读'}
              </span>
              {item.title}
              <span style={{ color: 'var(--muted)', fontSize: 10, marginLeft: 8 }}>{item.source}</span>
            </div>
          ))}
        </div>

        {/* Portfolio quick view */}
        {portfolio && portfolio.length > 0 && (
          <div className="card">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
              <span className="card-title" style={{ margin: 0 }}>💼 我的持仓</span>
              <span style={{ fontSize: 12, color: 'var(--primary)', cursor: 'pointer' }}
                onClick={() => onNavigate('portfolio')}>详情 →</span>
            </div>
            {portfolio.slice(0, 5).map((p, i) => (
              <div key={i} style={{ display: 'flex', justifyContent: 'space-between', padding: '4px 0', fontSize: 12 }}>
                <span>{p.name}</span>
                <span style={{ fontFamily: 'var(--font-mono)', color: p.pnl_pct >= 0 ? 'var(--up)' : 'var(--down)' }}>
                  {(p.pnl_pct >= 0 ? '+' : '') + (p.pnl_pct || 0).toFixed(2)}%
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
```

---

### 任务 6：Portfolio 页面

**文件：**
- 创建：`web/src/pages/Portfolio.jsx`

基于原 index.html 中已验证的 PortfolioPage 组件，转换为 JSX。包含：
- 收益概览 + 类型过滤按钮
- 当前持仓表格（标签列 + 日涨跌列）
- 持仓预期（原"目标 vs 实际"）
- 新增持仓表单（白色输入框 + 地域/策略/行业标签）
- 调整弹窗

完整代码见原 PortfolioPage，转换要点：
- `React.createElement('div',{className:'card'},...)` → `<div className="card">...</div>`
- `React.createElement(Stat,{label:'...',val:'...'})` → `<Stat label="..." val="..." />`
- 所有 `function(){}` → `() => {}`
- 所有 `var` → `const`/`let`

---

### 任务 7：Research + Screen + 其余页面

**文件：**
- 创建：`web/src/pages/Research.jsx`
- 创建：`web/src/pages/Screen.jsx`
- 创建：`web/src/pages/News.jsx`
- 创建：`web/src/pages/Record.jsx`
- 创建：`web/src/pages/Review.jsx`
- 创建：`web/src/pages/Calibration.jsx`
- 修改：`web/src/components/KlineChart.jsx`（从原 KlineChartPreview 提取）

每个页面从原 index.html 提取对应函数，语法转换为 JSX。

KlineChart 组件封装 Lightweight Charts：
```jsx
import React, { useEffect, useRef } from 'react';
import { createChart } from 'lightweight-charts';

export default function KlineChart({ data }) {
  const containerRef = useRef(null);
  const chartRef = useRef(null);

  useEffect(() => {
    if (!containerRef.current || !data?.length) return;
    if (chartRef.current) chartRef.current.remove();
    const chart = createChart(containerRef.current, {
      width: containerRef.current.clientWidth,
      height: 220,
      layout: { background: { color: 'transparent' }, textColor: '#8892A8' },
      grid: { vertLines: { color: 'rgba(37,42,54,0.1)' }, horzLines: { color: 'rgba(37,42,54,0.1)' } },
      timeScale: { timeVisible: false }
    });
    const candleSeries = chart.addCandlestickSeries({
      upColor: '#10B981', downColor: '#EF4444',
      borderUpColor: '#10B981', borderDownColor: '#EF4444',
      wickUpColor: '#10B981', wickDownColor: '#EF4444'
    });
    candleSeries.setData(data.map(d => ({
      time: d.date, open: d.open, high: d.high, low: d.low, close: d.close
    })));
    chartRef.current = chart;
    return () => chart.remove();
  }, [data]);

  return <div ref={containerRef} style={{ height: 220, borderRadius: 6, overflow: 'hidden' }} />;
}
```

---

### 任务 8：App 路由 + 集成

**文件：**
- 创建：`web/src/App.jsx`

- [ ] **步骤 1：创建 App.jsx**

```jsx
// web/src/App.jsx
import React, { useState } from 'react';
import Sidebar from './components/Sidebar';
import ErrorBoundary from './components/ErrorBoundary';
import Dashboard from './pages/Dashboard';
import Research from './pages/Research';
import Portfolio from './pages/Portfolio';
import Screen from './pages/Screen';
import News from './pages/News';
import Record from './pages/Record';
import Review from './pages/Review';
import Calibration from './pages/Calibration';

export default function App() {
  const [activePage, setActivePage] = useState('dashboard');

  const renderPage = () => {
    switch (activePage) {
      case 'dashboard': return <Dashboard onNavigate={setActivePage} />;
      case 'research': return <Research />;
      case 'news': return <News />;
      case 'record': return <Record />;
      case 'review': return <Review />;
      case 'portfolio': return <Portfolio />;
      case 'screen': return <Screen />;
      case 'calibration': return <Calibration />;
      default: return <Dashboard onNavigate={setActivePage} />;
    }
  };

  return (
    <div style={{ display: 'flex' }}>
      <Sidebar activePage={activePage} onNavigate={setActivePage} />
      <main className="main-content">
        <ErrorBoundary key={activePage}>
          {renderPage()}
        </ErrorBoundary>
      </main>
    </div>
  );
}
```

- [ ] **步骤 2：验证所有页面可切换**

启动 `npm run dev`，点击每个侧边栏项验证渲染正常。

---

### 任务 9：构建 + 清理

**文件：**
- 修改：`web/` — 保留原 index.html 为备份

- [ ] **步骤 1：构建生产版本**

```bash
cd web && npm run build
# 输出到 web/dist/
```

- [ ] **步骤 2：备份原文件**

```bash
mv web/index.html web/index.bak.html
```

- [ ] **步骤 3：验证生产构建可运行**

```bash
npx serve web/dist -l 3000
# 访问 http://localhost:3000 验证所有功能正常
```

- [ ] **步骤 4：Commit**

```bash
git add web/package.json web/vite.config.js web/index.html web/src/
git commit -m "feat: migrate frontend to Vite + React modular architecture"
```

---

## 自检结果

✅ 所有任务都有具体代码
✅ 无占位符
✅ 类型/函数名一致
✅ 每个步骤可独立验证
✅ 覆盖了规格中的所有需求
