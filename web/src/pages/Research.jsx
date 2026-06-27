import React, { useState, useCallback, useEffect, useRef } from 'react';
import KlineChart from '../components/KlineChart';
import { apiFetch } from '../api';

export default function Research() {
  const [query, setQuery] = useState('');
  const [suggestions, setSuggestions] = useState([]);
  const [klineData, setKlineData] = useState(null);
  const [stockInfo, setStockInfo] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [kPeriod, setKPeriod] = useState('日线');
  const [subIndicator, setSubIndicator] = useState('macd');
  const searchRef = useRef(null);

  // Period mapping
  const periodDays = { '日线': 500, '周线': 104, '月线': 48 };

  // Close suggestions on outside click
  useEffect(() => {
    const handler = (e) => {
      if (searchRef.current && !searchRef.current.contains(e.target)) setSuggestions([]);
    };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, []);

  // Search suggestions debounced
  const searchStocks = useCallback(async (q) => {
    if (q.length < 1) { setSuggestions([]); return; }
    const res = await apiFetch('/api/stock/search?q=' + encodeURIComponent(q));
    if (res?.length) setSuggestions(res.slice(0, 8));
    else setSuggestions([]);
  }, []);

  // Main research action
  const doResearch = useCallback(async () => {
    if (!query.trim()) return;
    setLoading(true);
    setError('');
    setStockInfo(null);
    setKlineData(null);

    let code = query.trim();
    if (!/^\d/.test(code)) {
      const res = await apiFetch('/api/stock/search?q=' + encodeURIComponent(code));
      if (res?.length) code = res[0].code.replace(/^(sh|sz|bj)/, '');
      else { setError('未找到该股票'); setLoading(false); return; }
    }

    const days = periodDays[kPeriod];
    const [kData, fData] = await Promise.all([
      apiFetch(`/api/stock/kline/${code}?days=${days}`),
      apiFetch('/api/stock/fundamentals/' + code),
    ]);

    if (kData?.length) setKlineData({ code, data: kData });
    if (fData) setStockInfo(fData);
    setSuggestions([]);
    setLoading(false);
  }, [query, kPeriod]);

  // Re-fetch when period changes
  useEffect(() => {
    if (klineData?.code) doResearch();
  }, [kPeriod]);

  // Filtered kline for display
  const filteredKline = klineData ? klineData.data.slice(-periodDays[kPeriod]) : null;

  return (
    <div style={{ display: 'flex', gap: 16, height: 'calc(100vh - 100px)' }}>
      {/* Left sidebar */}
      <div style={{ width: 300, flexShrink: 0, display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div className="card" ref={searchRef}>
          <input className="form-input" placeholder="输入代码 如 600519" value={query}
            onChange={e => { setQuery(e.target.value); searchStocks(e.target.value); }}
            onKeyDown={e => e.key === 'Enter' && doResearch()}
            style={{ maxWidth: '100%' }} />
          {suggestions.length > 0 && (
            <div style={{ position: 'absolute', background: 'var(--surface-solid)', border: '1px solid var(--border-strong)', borderRadius: 4, marginTop: 2, zIndex: 50, width: 268 }}>
              {suggestions.map(s => (
                <div key={s.code} onClick={() => { setQuery(s.code.replace(/^(sh|sz|bj)/, '')); setSuggestions([]); }}
                  style={{ padding: '6px 10px', cursor: 'pointer', fontSize: 11, borderBottom: '1px solid var(--border)' }}>
                  <span style={{ fontFamily: 'var(--font-mono)', color: 'var(--amber)', marginRight: 8 }}>{s.code}</span>
                  <span>{s.name}</span>
                </div>
              ))}
            </div>
          )}
          <button className="btn" onClick={doResearch} disabled={loading}
            style={{ width: '100%', marginTop: 8 }}>{loading ? '搜索中…' : '搜索'}</button>
          {error && <div style={{ color: 'var(--down)', fontSize: 11, marginTop: 4 }}>{error}</div>}
        </div>

        {/* Stock info */}
        {stockInfo && (
          <div className="card">
            <div className="card-title">
              <span style={{ fontSize: 16, fontWeight: 700, color: 'var(--primary)' }}>{stockInfo.name || klineData?.code}</span>
            </div>
            {stockInfo.close && (
              <div style={{ fontSize: 20, fontFamily: 'var(--font-mono)', fontWeight: 700, color: stockInfo.change_pct >= 0 ? 'var(--up)' : 'var(--down)' }}>
                ¥{stockInfo.close?.toFixed(2)}
              </div>
            )}
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '4px 12px', marginTop: 8, fontSize: 11 }}>
              {stockInfo.pe != null && <div><span style={{ color: 'var(--muted)' }}>PE：</span>{stockInfo.pe?.toFixed(1)}</div>}
              {stockInfo.pb != null && <div><span style={{ color: 'var(--muted)' }}>PB：</span>{stockInfo.pb?.toFixed(1)}</div>}
              {stockInfo.market_cap != null && <div><span style={{ color: 'var(--muted)' }}>市值：</span>{(stockInfo.market_cap / 1e8).toFixed(0)}亿</div>}
              {stockInfo.volume != null && <div><span style={{ color: 'var(--muted)' }}>量：</span>{(stockInfo.volume / 10000).toFixed(0)}万</div>}
            </div>
          </div>
        )}
      </div>

      {/* Main content */}
      <div style={{ flex: 1, overflow: 'auto' }}>
        {klineData ? (
          <div className="card">
            <div className="card-title" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span>{klineData.code} K线图</span>
              <div style={{ display: 'flex', gap: 4 }}>
                {['日线', '周线', '月线'].map(p => (
                  <button key={p} onClick={() => setKPeriod(p)}
                    style={{ padding: '2px 8px', borderRadius: 3, border: kPeriod === p ? '1px solid var(--primary)' : '1px solid transparent',
                      background: kPeriod === p ? 'var(--primary-dim)' : 'transparent', color: kPeriod === p ? 'var(--primary)' : 'var(--muted)',
                      fontSize: 10, cursor: 'pointer' }}>{p}</button>
                ))}
                <button onClick={() => setSubIndicator(si => si === 'macd' ? 'kdj' : 'macd')}
                  style={{ padding: '2px 8px', borderRadius: 3, border: '1px solid var(--border)', background: 'transparent', color: 'var(--primary)', fontSize: 10, cursor: 'pointer', fontFamily: 'var(--font-mono)' }}>
                  {subIndicator.toUpperCase()}
                </button>
              </div>
            </div>
            <KlineChart data={klineData.data} height={360} subIndicator={subIndicator} />
            {/* OHLC bar */}
            {klineData.data.length > 0 && (() => {
              const last = klineData.data[klineData.data.length - 1];
              return (
                <div style={{ display: 'flex', gap: 16, marginTop: 8, fontSize: 11, fontFamily: 'var(--font-mono)' }}>
                  <span style={{ color: 'var(--muted)' }}>开 {last.open?.toFixed(2)}</span>
                  <span style={{ color: 'var(--up)' }}>高 {last.high?.toFixed(2)}</span>
                  <span style={{ color: 'var(--down)' }}>低 {last.low?.toFixed(2)}</span>
                  <span style={{ color: 'var(--text)', fontWeight: 600 }}>收 {last.close?.toFixed(2)}</span>
                  <span style={{ color: 'var(--muted)' }}>量 {(last.volume / 10000)?.toFixed(0)}万</span>
                </div>
              );
            })()}
          </div>
        ) : (
          <div style={{ color: 'var(--muted)', padding: 40, textAlign: 'center' }}>
            输入代码或名称搜索股票
          </div>
        )}
      </div>
    </div>
  );
}
