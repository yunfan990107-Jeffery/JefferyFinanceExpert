import React, { useState, useEffect, useRef } from 'react';
import KlineChart from '../components/KlineChart';
import { apiFetch } from '../api';
import './dashboard.css';

const cacheState = result => result && Array.isArray(result.items)
  && ['cached', 'empty', 'unavailable', 'error'].includes(result.status)
  ? result : { status: 'error', items: [] };
const cacheMessage = (status, kind) => ({
  loading: `正在读取${kind}缓存…`,
  empty: kind === '要闻' ? '暂无已存要闻；请前往信息总览查看或更新。' : `暂无${kind}缓存。`,
  unavailable: `${kind}缓存尚未建立。`,
  error: `${kind}缓存读取失败，请重试。`,
}[status]);

export default function Dashboard({ onNavigate }) {
  const [indices, setIndices] = useState([]);
  const [indexStatus, setIndexStatus] = useState('loading');
  const [newsStatus, setNewsStatus] = useState('loading');
  const [portfolioStatus, setPortfolioStatus] = useState('loading');
  const [selectedIndex, setSelectedIndex] = useState(null);
  const [klineData, setKlineData] = useState(null);
  const [news, setNews] = useState([]);
  const [portfolio, setPortfolio] = useState(null);
  const [marketTab, setMarketTab] = useState('A股');
  const [loading, setLoading] = useState(true);
  const [lastChecked, setLastChecked] = useState('');
  const [chartStatus, setChartStatus] = useState('empty');
  const chartRequest = useRef(0);
  const [subIndicator, setSubIndicator] = useState('macd');
  const [maMode, setMaMode] = useState('ma');
  const [syncOpen, setSyncOpen] = useState(false);
  const [syncDone, setSyncDone] = useState(false);
  const [syncError, setSyncError] = useState('');
  const syncPoll = useRef(null);

  const refresh = async () => {
    setLoading(true);
    setIndexStatus('loading'); setNewsStatus('loading'); setPortfolioStatus('loading');
    const results = await Promise.allSettled([
      apiFetch('/api/dashboard/indices'),
      apiFetch('/api/dashboard/news'),
      apiFetch('/api/portfolio'),
    ]);
    const [idxData, newsData, pfData] = results.map(r => r.status === 'fulfilled' ? r.value : null);
    const indexCache = cacheState(idxData), newsCache = cacheState(newsData);
    const nextIndices = indexCache.status === 'cached' ? indexCache.items : [];
    setIndices(nextIndices); setIndexStatus(indexCache.status);
    setNews(newsCache.status === 'cached' ? newsCache.items : []); setNewsStatus(newsCache.status);
    setPortfolio(Array.isArray(pfData?.positions) ? pfData.positions : []);
    setPortfolioStatus(Array.isArray(pfData?.positions) ? (pfData.positions.length ? 'cached' : 'empty') : 'error');
    setSelectedIndex(current => {
      const next = nextIndices.find(i => i.code === current?.code) || nextIndices[0];
      return next ? { ...next } : null;
    });
    chartRequest.current += 1;
    setKlineData(null);
    setLastChecked(new Date().toLocaleString('zh-CN', { hour12: false }));
    setLoading(false);
  };

  useEffect(() => { refresh(); }, []);
  useEffect(() => () => clearInterval(syncPoll.current), []);

  const [syncStage, setSyncStage] = useState('');

  const [pct1, setPct1] = useState(0);

  const doSync = async () => {
    clearInterval(syncPoll.current);
    setSyncOpen(true); setSyncDone(false); setSyncError(''); setSyncStage('启动中…'); setPct1(0);
    try {
      const response = await fetch('/api/sync/start', { method: 'POST' });
      if (!response.ok) throw new Error('start');
      const started = await response.json();
      if (!started.ok) throw new Error('start');
      syncPoll.current = setInterval(async () => {
        try {
          const res = await fetch('/api/sync/status');
          if (!res.ok) throw new Error('status');
          const d = await res.json();
          setSyncStage(d.stage || '');
          setPct1(d.pct1 || 0);
          if (d.done) {
            if (d.stage === '失败') setSyncError('同步失败，请检查数据源后重试。');
            setSyncDone(true); clearInterval(syncPoll.current);
          }
        } catch {
          setSyncError('同步状态读取失败，请稍后检查。');
          setSyncDone(true); clearInterval(syncPoll.current);
        }
      }, 800);
    } catch {
      setSyncError('同步启动失败，请重试。');
      setSyncDone(true);
    }
  };

  // Fetch K-line when index selected
  useEffect(() => {
    setKlineData(null);
    if (!selectedIndex) return;
    const request = ++chartRequest.current;
    setChartStatus('loading');
    apiFetch(`/api/dashboard/kline/${selectedIndex.code}?days=250`).then(d => {
      if (request !== chartRequest.current) return;
      const result = cacheState(d);
      setChartStatus(result.status);
      if (result.status === 'cached') setKlineData({ code: selectedIndex.code, data: result.items });
    });
    return () => { chartRequest.current += 1; };
  }, [selectedIndex]);

  const visibleIndices = indices.filter(i => i.market === marketTab || !i.market);
  const staleQuotes = visibleIndices.some(index => index.quote_date &&
    Date.now()-Date.parse(`${index.quote_date}T15:00:00+08:00`)>7*86400000);

  return (
    <div className="dashboard">
      {/* Page header */}
      <div className="dashboard-header">
        <h2 style={{ fontSize: 18, fontWeight: 700 }}>仪表盘</h2>
        <div className="dashboard-actions">
          <span className="dashboard-checked">最近检查：{lastChecked || '尚未完成'}</span>
          <button className="btn" onClick={() => onNavigate('paper-holdings')}>模拟持仓</button>
          <button className="btn" onClick={doSync} disabled={syncOpen && !syncDone}>同步数据（含 AI）</button>
          <button className="btn" onClick={refresh} disabled={loading}>
            {loading ? '读取中…' : '刷新页面'}
          </button>
        </div>
      </div>
      <p className="dashboard-note">刷新页面只读取已存数据。“同步数据”会下载行情并运行 AI 情报分析，可能消耗模型用量；信息更新也可前往信息总览。</p>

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
        <p className="dashboard-note">本地行情缓存 · 每张卡片标注实际行情日期，最近检查时间仅表示页面读取时间。</p>
        {staleQuotes&&<p className="dashboard-stale" role="status">部分行情已超过 7 个自然日，请核对截止日期；刷新页面不会更新行情。</p>}
        {indexStatus !== 'cached' && <p role="status" className="dashboard-note">{cacheMessage(indexStatus, '指数')}</p>}
        {indexStatus === 'cached' && !visibleIndices.length && <p className="dashboard-note">暂无{marketTab}指数缓存。</p>}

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
                {Number.isFinite(idx.change_pct) ? `${idx.change_pct >= 0 ? '+' : ''}${idx.change_pct.toFixed(2)}%` : '涨跌幅未知'}
              </div>
              <div className="dashboard-note">{idx.quote_date ? `行情截至：${idx.quote_date}` : '行情日期未知'}</div>
            </div>
          ))}
        </div>

        {/* K-line chart for selected index */}
        {selectedIndex && chartStatus !== 'cached' && <p className="dashboard-note">{cacheMessage(chartStatus, 'K线')}</p>}
        {selectedIndex && klineData?.code === selectedIndex.code && (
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
      <div className="dashboard-bottom">
        {/* News */}
        <div className="card">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
            <span className="card-title" style={{ margin: 0 }}>📰 要闻</span>
            <button className="btn" onClick={() => onNavigate('news')}>信息总览 →</button>
          </div>
          <p className="dashboard-note">已存要闻 · 仅展示缓存，不代表今日新增。</p>
          {newsStatus !== 'cached' && <p role="status" className="dashboard-note">{cacheMessage(newsStatus, '要闻')}</p>}
          {(news || []).slice(0, 6).map((item, i) => (
            <div key={i} style={{ padding: '6px 0', borderBottom: '1px solid rgba(37,42,54,0.06)', fontSize: 12 }}>
              {item.grade && <span className={`tag tag-${item.grade === '必读' ? 'must-read' : 'readable'}`}
                style={{ marginRight: 8, fontSize: 11, padding: '1px 5px' }}>{item.grade}</span>}
              {item.title}
              <span className="dashboard-note"> {item.source} · 发布：{item.published_at || '未知'}</span>
            </div>
          ))}
        </div>

        {/* Portfolio + Hot Sectors */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {/* Hot Sectors */}
          <div className="card">
            <span className="card-title">🔥 热门板块</span>
            <p className="dashboard-note">暂无板块行情数据。</p>
          </div>

          <div className="card">
            <span className="card-title">长期投资</span>
            <p className="dashboard-note">查看实盘持仓、目标偏差和下一笔投入。</p>
            <button className="btn" type="button" onClick={() => onNavigate('long-term-investing')}>打开投资总览</button>
          </div>
          {portfolioStatus !== 'cached' && <div className="card"><span className="card-title">历史持仓</span><p className="dashboard-note">{portfolioStatus === 'loading' ? '正在读取持仓…' : portfolioStatus === 'error' ? '持仓读取失败，请重试。' : '暂无持仓。'}</p></div>}
          {portfolio && portfolio.length > 0 && (
            <div className="card">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
                <span className="card-title" style={{ margin: 0 }}>历史持仓</span>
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
          <span>查看已记录预测与复盘结果</span>
        </div>
        <button className="btn" style={{ padding: '4px 10px', fontSize: 11 }} onClick={() => onNavigate('review')}>去复盘 →</button>
      </div>

      {/* 同步进度弹窗 */}
      {syncOpen && (
        <div style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.3)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 100 }}
          onClick={() => syncDone && setSyncOpen(false)}>
          <div role="dialog" aria-modal="true" aria-label="数据同步进度" style={{ background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 10, padding: 24, width: 'min(420px, calc(100% - 32px))', boxSizing: 'border-box', boxShadow: 'var(--shadow-lg)' }}
            onClick={e => e.stopPropagation()}>
            <div style={{ fontSize: 17, fontWeight: 600, marginBottom: 20, textAlign: 'center' }}>
              {syncError ? '同步未完成' : syncDone ? '同步任务已结束' : '数据同步中（含 AI）'}
            </div>
            {syncError && <p role="alert">{syncError}</p>}
            {/* 总进度条 */}
            <div style={{ fontSize: 13, color: 'var(--text-secondary)', marginBottom: 6 }}>{syncStage || '准备中…'}</div>
            <div style={{ height: 10, background: 'var(--border)', borderRadius: 5, overflow: 'hidden', marginBottom: 10 }}>
              <div style={{ height: 10, borderRadius: 5, background: syncDone && !syncError ? 'var(--up)' : 'var(--primary)', width: (syncDone && !syncError ? 100 : pct1 || 0) + '%', transition: 'width 0.4s ease' }} />
            </div>
            <div style={{ fontSize: 12, color: 'var(--muted)', textAlign: 'center', fontFamily: 'var(--font-mono)' }}>
              {syncDone && !syncError ? '100%' : (pct1 || 0) + '%'}
            </div>
            {syncDone && (
              <button className="btn" style={{ marginTop: 20, width: '100%' }} onClick={async () => { setSyncOpen(false); if (!syncError) await refresh(); }}>{syncError ? '关闭' : '关闭并刷新页面'}</button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
