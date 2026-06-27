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

  // Fetch K-line when index selected
  useEffect(() => {
    if (!selectedIndex || selectedIndex.code?.startsWith('NDX') || selectedIndex.code?.startsWith('HSI')) return;
    apiFetch(`/api/stock/kline/${selectedIndex.code}?days=90`).then(d => {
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
          <div style={{ height: 280 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
              <span style={{ fontSize: 11, color: 'var(--muted)' }}>{selectedIndex.name} — K线图</span>
            </div>
            <KlineChart data={klineData.data} height={260} subIndicator="macd" />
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
    </div>
  );
}
