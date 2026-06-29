import React, { useState, useEffect } from 'react';
import KlineChart from '../components/KlineChart';
import { apiFetch } from '../api';

const MOCK_INDICES = [
  { code: '000001', name: '上证指数', close: 4027, change_pct: -2.26, market: 'A股' },
  { code: '399001', name: '深证成指', close: 14023, change_pct: -1.83, market: 'A股' },
  { code: '399006', name: '创业板指', close: 2987, change_pct: -1.52, market: 'A股' },
  { code: '000688', name: '科创50', close: 2032, change_pct: -1.65, market: 'A股' },
  { code: 'NDX', name: '纳斯达克', close: 18976, change_pct: 0.42, market: '海外' },
  { code: 'HSI', name: '恒生指数', close: 19812, change_pct: -0.83, market: '海外' },
];

const MOCK_SECTORS = [
  { name: '半导体', change_pct: 3.2 }, { name: '白酒', change_pct: 1.8 },
  { name: 'AI', change_pct: 4.5 }, { name: '新能源', change_pct: -0.6 },
  { name: '银行', change_pct: 0.2 }, { name: '医药', change_pct: -1.3 },
];

export default function Dashboard({ onNavigate }) {
  const [indices, setIndices] = useState(MOCK_INDICES);
  const [selectedIndex, setSelectedIndex] = useState(null);
  const [klineData, setKlineData] = useState(null);
  const [news, setNews] = useState([]);
  const [newsTab, setNewsTab] = useState('国内');
  const [portfolio, setPortfolio] = useState(null);
  const [marketTab, setMarketTab] = useState('A股');
  const [loading, setLoading] = useState(false);
  const [lastUpdate, setLastUpdate] = useState('');
  const [subIndicator, setSubIndicator] = useState('macd');
  const [maMode, setMaMode] = useState('ma');
  const [syncOpen, setSyncOpen] = useState(false);
  const [syncLines, setSyncLines] = useState([]);
  const [syncDone, setSyncDone] = useState(false);

  const refresh = async () => {
    setLoading(true);
    const [idxData, newsData, pfData] = await Promise.all([
      apiFetch('/api/market/indices'),
      apiFetch('/api/news'),
      apiFetch('/api/portfolio'),
    ]);
    if (idxData?.length) setIndices(idxData);
    if (newsData) setNews(newsData);
    if (pfData) setPortfolio(pfData.positions || []);
    setLastUpdate(new Date().toLocaleString('zh-CN', { hour12: false }));
    setLoading(false);
  };

  useEffect(() => { refresh(); }, []);
  // Auto-select first index for K-line
  useEffect(() => {
    if (indices.length > 0 && !selectedIndex) {
      const first = indices.find(i => !i.code?.startsWith('NDX') && !i.code?.startsWith('HSI'));
      if (first) setSelectedIndex(first);
    }
  }, [indices]);

  const [syncStage, setSyncStage] = useState('');
  const [syncLog, setSyncLog] = useState('');

  const [pct1, setPct1] = useState(0);
  const [pct2, setPct2] = useState(0);

  const doSync = async () => {
    setSyncOpen(true); setSyncDone(false); setSyncStage('启动中…'); setPct1(0); setPct2(0);
    const r = await fetch('/api/sync/start', { method: 'POST' });
    if (!r.ok) return;
    const poll = setInterval(async () => {
      try {
        const res = await fetch('/api/sync/status');
        const d = await res.json();
        setSyncStage(d.stage || '');
        setPct1(d.pct1 || 0);
        setPct2(d.pct2 || 0);
        if (d.done) { setSyncDone(true); clearInterval(poll); }
      } catch (e) { clearInterval(poll); }
    }, 800);
  };

  // Fetch K-line when index selected
  useEffect(() => {
    if (!selectedIndex || selectedIndex.code?.startsWith('NDX') || selectedIndex.code?.startsWith('HSI')) return;
    apiFetch(`/api/stock/kline/${selectedIndex.code}?days=250`).then(d => {
      if (d?.length) setKlineData({ code: selectedIndex.code, data: d });
    });
  }, [selectedIndex]);

  const visibleIndices = indices.filter(i => i.market === marketTab || !i.market);
  const now = new Date();
  const timeStr = lastUpdate || `${now.getFullYear()}/${now.getMonth()+1}/${now.getDate()} ${String(now.getHours()).padStart(2,'0')}:${String(now.getMinutes()).padStart(2,'0')}:${String(now.getSeconds()).padStart(2,'0')}`;

  return (
    <div>
      {/* Page header */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
        <h2 style={{ fontSize: 18, fontWeight: 700 }}>仪表盘</h2>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
          <span style={{ fontSize: 10, color: 'var(--muted)' }}>{timeStr}</span>
          <button className="btn" style={{ fontSize: 10, padding: '3px 10px' }} onClick={doSync}>更新数据</button>
          <button className="btn" style={{ fontSize: 10, padding: '3px 10px' }} onClick={refresh} disabled={loading}>
            {loading ? '刷新中…' : '刷新'}
          </button>
        </div>
      </div>

      {/* Market overview */}
      <div className="card" style={{ marginBottom: 16 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 12 }}>
          <span className="card-title" style={{ margin: 0 }}>市场总览</span>
          <div style={{ display: 'flex', gap: 4 }}>
            {['A股', '海外'].map(tab => (
              <button key={tab} onClick={() => setMarketTab(tab)}
                style={{ padding: '3px 10px', borderRadius: 4, border: '1px solid ' + (marketTab === tab ? 'var(--primary)' : 'var(--border)'),
                  background: marketTab === tab ? 'var(--primary-dim)' : 'transparent', color: marketTab === tab ? 'var(--primary)' : 'var(--muted)', fontSize: 11, cursor: 'pointer' }}>{tab}</button>
            ))}
          </div>
        </div>

        {/* Index cards */}
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(140px, 1fr))', gap: 8, marginBottom: 12 }}>
          {visibleIndices.map(idx => (
            <div key={idx.code} className="card" style={{ padding: '10px 14px', cursor: 'pointer',
              background: selectedIndex?.code === idx.code ? 'var(--primary-dim)' : 'var(--surface)' }}
              onClick={() => setSelectedIndex(idx)}>
              <div style={{ fontSize: 11, color: selectedIndex?.code === idx.code ? 'var(--primary)' : 'var(--muted)' }}>{idx.name}</div>
              <div style={{ fontSize: 18, fontFamily: 'var(--font-mono)', fontWeight: 700, marginTop: 4 }}>
                {idx.close?.toLocaleString()}
              </div>
              <div style={{ fontSize: 12, fontFamily: 'var(--font-mono)', marginTop: 2,
                color: idx.change_pct >= 0 ? 'var(--up)' : 'var(--down)' }}>
                {(idx.change_pct >= 0 ? '+' : '') + idx.change_pct?.toFixed(2)}%
              </div>
            </div>
          ))}
        </div>

        {/* K-line chart for selected index */}
        {selectedIndex && klineData && (
          <div style={{ minHeight: 380 }}>
            <div style={{ fontSize: 15, color: 'var(--muted)', marginBottom: 4 }}>{selectedIndex.name} — K线图 [{klineData.data.length}条]</div>
            <KlineChart data={klineData.data} height={500} subIndicator={subIndicator} maMode={maMode} />
            <div style={{ display: 'flex', gap: 6, marginTop: 4 }}>
              <button onClick={() => setMaMode('ma')}
                style={{ padding: '4px 14px', borderRadius: 4, border: '1px solid ' + (maMode === 'ma' ? 'var(--primary)' : 'var(--border)'), background: maMode === 'ma' ? 'var(--primary-dim)' : 'transparent', color: maMode === 'ma' ? 'var(--primary)' : 'var(--muted)', fontSize: 13, cursor: 'pointer' }}>均线 MA</button>
              <button onClick={() => setMaMode('zg')}
                style={{ padding: '4px 14px', borderRadius: 4, border: '1px solid ' + (maMode === 'zg' ? 'var(--primary)' : 'var(--border)'), background: maMode === 'zg' ? 'var(--primary-dim)' : 'transparent', color: maMode === 'zg' ? 'var(--primary)' : 'var(--muted)', fontSize: 13, cursor: 'pointer' }}>Z哥 黄白线</button>
              <span style={{ width: 1, background: 'var(--border)', margin: '0 4px' }} />
              <button onClick={() => setSubIndicator('macd')}
                style={{ padding: '4px 14px', borderRadius: 4, border: '1px solid ' + (subIndicator === 'macd' ? 'var(--primary)' : 'var(--border)'), background: subIndicator === 'macd' ? 'var(--primary-dim)' : 'transparent', color: subIndicator === 'macd' ? 'var(--primary)' : 'var(--muted)', fontSize: 13, cursor: 'pointer', fontFamily: 'var(--font-mono)', fontWeight: 600 }}>MACD</button>
              <button onClick={() => setSubIndicator('kdj')}
                style={{ padding: '4px 14px', borderRadius: 4, border: '1px solid ' + (subIndicator === 'kdj' ? 'var(--primary)' : 'var(--border)'), background: subIndicator === 'kdj' ? 'var(--primary-dim)' : 'transparent', color: subIndicator === 'kdj' ? 'var(--primary)' : 'var(--muted)', fontSize: 13, cursor: 'pointer', fontFamily: 'var(--font-mono)', fontWeight: 600 }}>KDJ</button>
            </div>
            {klineData.data.length > 0 && (() => {
              const last = klineData.data[klineData.data.length - 1];
              return (
                <div style={{ display: 'flex', gap: 16, marginTop: 4, fontSize: 11, fontFamily: 'var(--font-mono)' }}>
                  <span style={{ color: 'var(--muted)' }}>开 {last.open?.toFixed(2)}</span>
                  <span style={{ color: 'var(--up)' }}>高 {last.high?.toFixed(2)}</span>
                  <span style={{ color: 'var(--down)' }}>低 {last.low?.toFixed(2)}</span>
                  <span style={{ color: 'var(--text)', fontWeight: 600 }}>收 {last.close?.toFixed(2)}</span>
                  <span style={{ color: 'var(--muted)' }}>量 {(last.volume / 10000)?.toFixed(0)}万</span>
                </div>
              );
            })()}
          </div>
        )}
      </div>

      {/* Bottom grid: News + Portfolio */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
        {/* News */}
        <div className="card">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
            <span className="card-title" style={{ margin: 0 }}>📰 要闻</span>
            {['国内', '国际'].map(tab => (
              <button key={tab} onClick={() => setNewsTab(tab)}
                style={{ padding: '3px 10px', borderRadius: 4, border: '1px solid ' + (newsTab === tab ? 'var(--primary)' : 'transparent'),
                  background: newsTab === tab ? 'var(--primary-dim)' : 'transparent', color: newsTab === tab ? 'var(--primary)' : 'var(--muted)', fontSize: 11, cursor: 'pointer' }}>{tab}</button>
            ))}
          </div>
          {(news || []).slice(0, 6).map((item, i) => (
            <div key={i} style={{ padding: '6px 0', borderBottom: '1px solid rgba(37,42,54,0.06)', fontSize: 12 }}>
              <span className={`tag tag-${item.grade === '必读' ? 'must-read' : 'readable'}`}
                style={{ marginRight: 8, fontSize: 9, padding: '1px 5px' }}>{item.grade || '可读'}</span>
              {item.title}
              <span style={{ color: 'var(--muted)', fontSize: 10, marginLeft: 8 }}>{item.source}</span>
            </div>
          ))}
        </div>

        {/* Portfolio + Hot Sectors */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {/* Hot Sectors */}
          <div className="card">
            <span className="card-title">🔥 热门板块</span>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
              {MOCK_SECTORS.map(s => (
                <span key={s.name} className="tag" style={{
                  background: s.change_pct >= 0 ? 'var(--up-dim)' : 'var(--down-dim)',
                  color: s.change_pct >= 0 ? 'var(--up)' : 'var(--down)', fontSize: 11, cursor: 'pointer'
                }}>
                  {s.name} {s.change_pct >= 0 ? '↗' : '↘'} {Math.abs(s.change_pct).toFixed(1)}%
                </span>
              ))}
            </div>
          </div>

          {/* Portfolio mini */}
          {portfolio && portfolio.length > 0 && (
            <div className="card">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
                <span className="card-title" style={{ margin: 0 }}>💼 我的持仓</span>
                <span style={{ fontSize: 12, color: 'var(--primary)', cursor: 'pointer' }} onClick={() => onNavigate('portfolio')}>详情 →</span>
              </div>
              <div style={{ display: 'flex', gap: 8 }}>
                {portfolio.slice(0, 5).map((p, i) => (
                  <div key={i} className="card" style={{ flex: 1, padding: '8px 12px', textAlign: 'center' }}>
                    <div style={{ fontSize: 11, fontWeight: 600 }}>{p.name}</div>
                    <div style={{ fontSize: 14, fontFamily: 'var(--font-mono)', fontWeight: 700, marginTop: 4,
                      color: p.pnl_pct >= 0 ? 'var(--up)' : 'var(--down)' }}>
                      {(p.pnl_pct >= 0 ? '+' : '') + (p.pnl_pct || 0).toFixed(1)}%
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Calibration bar */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '8px 14px',
        background: 'var(--primary-dim)', borderRadius: 8, border: '1px solid rgba(79,107,255,0.1)', marginTop: 16 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12, color: 'var(--text-secondary)' }}>
          <span style={{ fontWeight: 600, color: 'var(--primary)' }}>校准提醒</span>
          <span>本月 Brier 0.18 · 3条待复盘</span>
        </div>
        <button className="btn" style={{ padding: '4px 10px', fontSize: 11 }} onClick={() => onNavigate('review')}>去复盘 →</button>
      </div>

      {/* 同步进度弹窗 */}
      {syncOpen && (
        <div style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.3)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 100 }}
          onClick={() => syncDone && setSyncOpen(false)}>
          <div style={{ background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 10, padding: 28, minWidth: 380, boxShadow: 'var(--shadow-lg)' }}
            onClick={e => e.stopPropagation()}>
            <div style={{ fontSize: 17, fontWeight: 600, marginBottom: 20, textAlign: 'center' }}>
              {syncDone ? '✓ 更新完成' : '数据更新中'}
            </div>
            {/* K线进度 */}
            <div style={{ fontSize: 13, color: 'var(--text-secondary)', marginBottom: 6 }}>个股/指数K线</div>
            <div style={{ height: 8, background: 'var(--border)', borderRadius: 4, overflow: 'hidden', marginBottom: 14 }}>
              <div style={{ height: 8, borderRadius: 4, background: syncDone ? 'var(--up)' : 'var(--primary)', width: (syncDone ? 100 : pct1 || 5) + '%', transition: 'width 0.5s ease' }} />
            </div>
            {/* 板块进度 */}
            <div style={{ fontSize: 13, color: 'var(--text-secondary)', marginBottom: 6 }}>板块数据 / 指标计算</div>
            <div style={{ height: 8, background: 'var(--border)', borderRadius: 4, overflow: 'hidden', marginBottom: 14 }}>
              <div style={{ height: 8, borderRadius: 4, background: syncDone ? 'var(--up)' : 'var(--primary)', width: (syncDone ? 100 : pct2 || 5) + '%', transition: 'width 0.5s ease' }} />
            </div>
            <div style={{ fontSize: 13, color: 'var(--muted)', textAlign: 'center' }}>{syncStage}</div>
            {syncDone && (
              <button className="btn" style={{ marginTop: 20, width: '100%' }} onClick={() => { setSyncOpen(false); setKlineData(null); setSelectedIndex(null); refresh(); }}>关闭并刷新</button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
