import React, { useState, useEffect, useRef } from 'react';
import { createChart } from 'lightweight-charts';
import { apiFetch } from '../api';

export default function Research() {
  const [query, setQuery] = useState('');
  const [klineData, setKlineData] = useState(null);
  const [stockInfo, setStockInfo] = useState(null);
  const [loading, setLoading] = useState(false);
  const containerRef = useRef(null);
  const chartRef = useRef(null);

  const doResearch = async () => {
    if (!query.trim()) return;
    setLoading(true);
    let code = query.trim();
    if (!/^\d/.test(code)) {
      const res = await apiFetch('/api/stock/search?q=' + encodeURIComponent(code));
      if (res && res.length) code = res[0].code.replace(/^(sh|sz|bj)/, '');
      else { setLoading(false); return; }
    }
    const [kData, fData] = await Promise.all([
      apiFetch('/api/stock/kline/' + code + '?days=500'),
      apiFetch('/api/stock/fundamentals/' + code),
    ]);
    if (kData?.length) setKlineData({ code, data: kData });
    if (fData) setStockInfo(fData);
    setLoading(false);
  };

  useEffect(() => {
    if (!containerRef.current || !klineData?.data?.length) return;
    if (chartRef.current) chartRef.current.remove();
    const chart = createChart(containerRef.current, {
      width: containerRef.current.clientWidth,
      height: 400,
      layout: { background: { color: 'transparent' }, textColor: '#8892A8' },
      grid: { vertLines: { color: 'rgba(37,42,54,0.1)' }, horzLines: { color: 'rgba(37,42,54,0.1)' } },
      timeScale: { timeVisible: true }
    });
    const candleSeries = chart.addCandlestickSeries({
      upColor: '#10B981', downColor: '#EF4444',
      borderUpColor: '#10B981', borderDownColor: '#EF4444',
      wickUpColor: '#10B981', wickDownColor: '#EF4444'
    });
    candleSeries.setData(klineData.data.map(d => ({
      time: d.date, open: d.open, high: d.high, low: d.low, close: d.close
    })));
    chartRef.current = chart;
    return () => chart.remove();
  }, [klineData]);

  return (
    <div style={{ display: 'flex', gap: 16, height: 'calc(100vh - 100px)' }}>
      <div style={{ width: 300, flexShrink: 0, display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div className="card">
          <input className="form-input" placeholder="输入代码 如 600519" value={query}
            onChange={e => setQuery(e.target.value)}
            onKeyDown={e => e.key === 'Enter' && doResearch()}
            style={{ maxWidth: '100%' }} />
          <button className="btn" onClick={doResearch} disabled={loading}
            style={{ width: '100%', marginTop: 8 }}>搜索</button>
        </div>
        {stockInfo && (
          <div className="card">
            <div className="card-title">基本信息</div>
            {Object.entries(stockInfo).filter(([k]) => k !== 'code').map(([k, v]) => (
              <div key={k} style={{ fontSize: 11, marginBottom: 4 }}>
                <span style={{ color: 'var(--muted)' }}>{k}：</span>
                <span>{typeof v === 'number' ? v.toLocaleString() : v}</span>
              </div>
            ))}
          </div>
        )}
      </div>
      <div style={{ flex: 1 }}>
        {klineData ? (
          <div className="card">
            <div className="card-title">{klineData.code} K线图</div>
            <div ref={containerRef} style={{ height: 400, borderRadius: 6, overflow: 'hidden' }} />
            <div style={{ display: 'flex', gap: 16, marginTop: 8, fontSize: 11, fontFamily: 'var(--font-mono)' }}>
              <span style={{ color: 'var(--muted)' }}>开 {klineData.data[klineData.data.length - 1]?.open?.toFixed(2)}</span>
              <span style={{ color: 'var(--up)' }}>高 {klineData.data[klineData.data.length - 1]?.high?.toFixed(2)}</span>
              <span style={{ color: 'var(--down)' }}>低 {klineData.data[klineData.data.length - 1]?.low?.toFixed(2)}</span>
              <span style={{ color: 'var(--text)', fontWeight: 600 }}>收 {klineData.data[klineData.data.length - 1]?.close?.toFixed(2)}</span>
            </div>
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
