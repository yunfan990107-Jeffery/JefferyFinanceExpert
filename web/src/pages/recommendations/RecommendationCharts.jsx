import React, { useEffect, useState } from 'react';
import KlineChart from '../../components/KlineChart';
import BrickChart from '../../components/research/BrickChart';
import './RecommendationCharts.css';

const PERIODS = [5, 20, 60];

export default function RecommendationCharts({ pick }) {
  const [request, setRequest] = useState({ key: null, loading: true });
  const [retry, setRetry] = useState(0);
  const [indicator, setIndicator] = useState('kdj');
  const [mode, setMode] = useState('ma');
  const [range, setRange] = useState(null);
  const key = pick?.id;

  useEffect(() => {
    if (!key) return;
    const controller = new AbortController();
    let alive = true;
    setRequest({ key, loading: true });
    setRange(null);
    fetch(`/api/daily-picks/recommendations/${encodeURIComponent(key)}/chart?days=250`, { signal: controller.signal })
      .then(async response => {
        if (!response.ok) throw new Error('chart unavailable');
        const { data } = await response.json();
        if (!data || (data.ts_code && data.ts_code !== pick.ts_code)) throw new Error('chart identity mismatch');
        if (alive) setRequest({ key, data });
      })
      .catch(() => { if (alive) setRequest({ key, error: true }); });
    return () => { alive = false; controller.abort(); };
  }, [key, pick?.ts_code, retry]);

  if (!key) return <div className="picks-chart-detail"><p>请选择一条推荐查看行情。</p></div>;
  const loading = request.key !== key || request.loading;
  const data = !loading && request.data;
  return <section className="picks-chart-detail" aria-label={`${pick.name || pick.ts_code}行情图表`}>
    {loading && <p role="status">正在加载可信行情…</p>}
    {!loading && request.error && <div role="alert"><p>行情加载失败，请稍后重试。</p>
      <button type="button" onClick={() => setRetry(value => value + 1)}>重试行情</button></div>}
    {data && <>
      <div className="picks-chart-detail__metadata">
        <strong>{pick.ts_code} · 行情截止 {data.as_of || '暂无'}</strong>
        <span>来源：{data.source || '暂无可信行情'}</span>
        <span>{data.adjustment_label || '价格口径未知'}{data.stale ? ' · 行情可能陈旧' : ''}</span>
      </div>
      {!!data.warnings?.length && <ul className="picks-chart-detail__notes">{data.warnings.map((warning, i) => <li key={i}>{warning}</li>)}</ul>}
      {data.status !== 'available' ? <p role="status">{data.message || '暂无可绘制行情。'}</p> : <>
        <div className="picks-chart-detail__controls">
          <div role="group" aria-label="主图均线">{[['ma', 'MA5/20/60'], ['zg', '黄白线']].map(([value, label]) =>
            <button type="button" key={value} aria-pressed={mode === value} onClick={() => setMode(value)}>{label}</button>)}</div>
          <div role="group" aria-label="技术指标">{[['kdj', 'KDJ'], ['macd', 'MACD']].map(([value, label]) =>
            <button type="button" key={value} aria-pressed={indicator === value} onClick={() => setIndicator(value)}>{label}</button>)}</div>
          <span>成交量（{data.volume_unit || '手'}）始终显示</span>
        </div>
        <KlineChart data={data.kline} zgSeries={data.chart} maMode={mode} maPeriods={PERIODS}
          subIndicator={indicator} height={520} onVisibleRangeChange={setRange} />
        <BrickChart data={data.chart?.brick || []} height={124} visibleRange={range} />
      </>}
    </>}
  </section>;
}
