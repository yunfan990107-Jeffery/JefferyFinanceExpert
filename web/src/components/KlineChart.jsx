import React, { useEffect, useRef } from 'react';
import { createChart } from 'lightweight-charts';
import { calcMACD, calcKDJ } from '../indicators';

const MA_COLORS = { 5: '#9CA3AF', 10: '#F59E0B', 20: '#3B82F6', 60: '#8B5CF6' };
const MA_PERIODS = [5, 10, 20, 60];
const KDJ_COLORS = { k: '#3B82F6', d: '#F59E0B', j: '#8B5CF6' };

export default function KlineChart({
  data,
  height = 700,
  subIndicator = 'macd',
  maMode = 'ma',
  maPeriods = MA_PERIODS,
  zgSeries = null,
  showZgLines = false,
  onVisibleRangeChange,
}) {
  const containerRef = useRef(null);

  useEffect(() => {
    if (!containerRef.current || !data?.length) return;
    const container = containerRef.current;
    container.innerHTML = '';

    const h = height;
    const cd = data.map(d => ({ time: d.date, open: d.open, high: d.high, low: d.low, close: d.close }));
    const vd = data.map(d => ({
      time: d.date, value: d.volume || 0,
      color: d.close >= d.open ? 'rgba(239,68,68,0.5)' : 'rgba(16,185,129,0.5)'
    }));

    // Main chart: candlesticks + MA lines
    const mainChart = createChart(containerRef.current, {
      layout: { background: { color: 'transparent' }, textColor: '#8892A8', attributionLogo: false },
      grid: { vertLines: { visible: false }, horzLines: { color: 'rgba(99,130,255,0.03)' } },
      crosshair: { mode: 1, vertLine: { color: 'rgba(99,130,255,0.3)', style: 2, labelBackgroundColor: '#1a1f35' }, horzLine: { visible: false } },
      rightPriceScale: { borderColor: 'rgba(99,130,255,0.15)', autoScale: true, scaleMargins: { top: 0.05, bottom: 0.05 } },
      timeScale: { borderColor: 'rgba(99,130,255,0.15)', timeVisible: false, barSpacing: 8, minBarSpacing: 2, rightOffset: 5 },
      width: containerRef.current.clientWidth,
      height: Math.round(h * 0.72),
    });
    mainChart.timeScale().applyOptions({ fixLeftEdge: true, fixRightEdge: true });
    mainChart.addCandlestickSeries({
      upColor: '#EF4444', downColor: '#10B981',
      borderUpColor: '#EF4444', borderDownColor: '#10B981',
      wickUpColor: '#EF4444', wickDownColor: '#10B981',
      priceLineVisible: false,
    }).setData(cd);

    // Moving averages / Z哥黄白线
    if (maMode === 'ma') {
      maPeriods.forEach(p => {
        const maVals = [];
        for (let i = p - 1; i < data.length; i++) {
          let sum = 0;
          for (let j = i - p + 1; j <= i; j++) sum += data[j].close;
          maVals.push({ time: data[i].date, value: sum / p });
        }
        if (maVals.length) {
          const s = mainChart.addLineSeries({ color: MA_COLORS[p], lineWidth: 2, lastValueVisible: false, priceLineVisible: false });
          s.setData(maVals);
        }
      });
    } else if (maMode === 'zg') {
      // 白线 = EMA(EMA(close, 10), 10)
      const alpha = 2 / 11;  // span=10
      const whiteVals = [];
      let ema1 = data[0].close;
      let ema2 = ema1;
      for (let i = 0; i < data.length; i++) {
        if (i > 0) {
          ema1 = data[i].close * alpha + ema1 * (1 - alpha);
          ema2 = ema1 * alpha + ema2 * (1 - alpha);
        }
        whiteVals.push({ time: data[i].date, value: ema2 });
      }
      // 黄线 = (MA14 + MA28 + MA57 + MA114) / 4
      const yPeriods = [14, 28, 57, 114];
      const yellowVals = [];
      for (let i = 0; i < data.length; i++) {
        let sumMA = 0;
        for (const p of yPeriods) {
          const start = Math.max(0, i - p + 1);
          let s = 0;
          for (let j = start; j <= i; j++) s += data[j].close;
          sumMA += s / (i - start + 1);  // min_periods=1
        }
        yellowVals.push({ time: data[i].date, value: sumMA / 4 });
      }
      const white = mainChart.addLineSeries({ color: '#CBD5E1', lineWidth: 2, lastValueVisible: false, priceLineVisible: false });
      white.setData(zgSeries?.white_line || whiteVals);
      const yellow = mainChart.addLineSeries({ color: '#F59E0B', lineWidth: 2, lastValueVisible: false, priceLineVisible: false });
      yellow.setData(zgSeries?.yellow_line || yellowVals);
    }

    // Volume sub-chart
    const volDiv = document.createElement('div');
    volDiv.style.cssText = `width:100%;height:${Math.round(h * 0.10)}px`;
    containerRef.current.appendChild(volDiv);
    const volChart = createChart(volDiv, {
      layout: { background: { color: 'transparent' }, textColor: '#8892A8', attributionLogo: false },
      grid: { vertLines: { visible: false }, horzLines: { color: 'rgba(99,130,255,0.03)' } },
      crosshair: { mode: 1, vertLine: { color: 'rgba(99,130,255,0.2)', style: 2 }, horzLine: { visible: false } },
      rightPriceScale: { borderColor: 'rgba(99,130,255,0.15)', scaleMargins: { top: 0, bottom: 0 }, visible: false },
      timeScale: { visible: false, barSpacing: 8, minBarSpacing: 2 },
      handleScroll: false, handleScale: false,
    });
    volChart.timeScale().applyOptions({ fixLeftEdge: true, fixRightEdge: true });
    volChart.addHistogramSeries({ priceFormat: { type: 'volume' }, priceScaleId: '', priceLineVisible: false }).setData(vd);
    const syncVolume = range => {
      if (range) volChart.timeScale().setVisibleRange(range);
    };
    mainChart.timeScale().subscribeVisibleTimeRangeChange(syncVolume);

    // MACD/KDJ sub-chart
    const subDiv = document.createElement('div');
    subDiv.style.cssText = `width:100%;height:${Math.round(h * 0.18)}px`;
    containerRef.current.appendChild(subDiv);
    const subChart = createChart(subDiv, {
      layout: { background: { color: 'transparent' }, textColor: '#8892A8', attributionLogo: false },
      grid: { vertLines: { visible: false }, horzLines: { color: 'rgba(99,130,255,0.03)' } },
      crosshair: { mode: 1, vertLine: { color: 'rgba(99,130,255,0.2)', style: 2 }, horzLine: { visible: false } },
      rightPriceScale: { borderColor: 'rgba(99,130,255,0.15)' },
      timeScale: { visible: false, barSpacing: 8, minBarSpacing: 2 },
      handleScroll: false, handleScale: false,
    });
    subChart.timeScale().applyOptions({ fixLeftEdge: true, fixRightEdge: true });
    const syncSub = range => {
      if (range) subChart.timeScale().setVisibleRange(range);
    };
    mainChart.timeScale().subscribeVisibleTimeRangeChange(syncSub);

    const notifyVisibleRangeChange = range => {
      if (range) onVisibleRangeChange?.(range);
    };
    mainChart.timeScale().subscribeVisibleTimeRangeChange(notifyVisibleRangeChange);

    const subData = subIndicator === 'macd' ? calcMACD(data) : calcKDJ(data);
    if (subIndicator === 'macd' && subData) {
      const s1 = subChart.addLineSeries({ color: '#3B82F6', lineWidth: 1 }); s1.applyOptions({ lineStyle: 0, priceLineVisible: false });
      s1.setData(subData.dif.map((v, i) => v != null ? { time: data[i].date, value: v } : null).filter(Boolean));
      const s2 = subChart.addLineSeries({ color: '#F59E0B', lineWidth: 1 }); s2.applyOptions({ lineStyle: 0, priceLineVisible: false });
      s2.setData(subData.dea.map((v, i) => v != null ? { time: data[i].date, value: v } : null).filter(Boolean));
      subChart.addHistogramSeries({ priceScaleId: '', priceLineVisible: false }).setData(
        subData.macd.map((v, i) => v != null ? { time: data[i].date, value: v, color: v >= 0 ? 'rgba(239,68,68,0.6)' : 'rgba(16,185,129,0.6)' } : null).filter(Boolean));
    } else if (subIndicator === 'kdj' && subData) {
      Object.entries(KDJ_COLORS).forEach(([key, color]) => {
        const series = subChart.addLineSeries({ title: key.toUpperCase(), color, lineWidth: 2, priceLineVisible: false });
        series.setData(subData[key].map((v, i) => v != null ? { time: data[i].date, value: v } : null).filter(Boolean));
      });
      // 超买超卖参考线
      const ref100 = subChart.addLineSeries({ color: 'rgba(239,68,68,0.25)', lineWidth: 1, lineStyle: 2, priceLineVisible: false });
      ref100.setData(data.map(d => ({ time: d.date, value: 100 })));
      const ref0 = subChart.addLineSeries({ color: 'rgba(16,185,129,0.25)', lineWidth: 1, lineStyle: 2, priceLineVisible: false });
      ref0.setData(data.map(d => ({ time: d.date, value: 0 })));
    }

    mainChart.timeScale().fitContent();
    notifyVisibleRangeChange(mainChart.timeScale().getVisibleRange());

    const resize = width => {
      if (width > 0) [mainChart, volChart, subChart].forEach(chart => chart.applyOptions({ width }));
    };
    const observer = typeof ResizeObserver !== 'undefined'
      ? new ResizeObserver(entries => resize(entries[0]?.contentRect.width)) : null;
    const onResize = () => resize(container.clientWidth);
    observer?.observe(container);
    if (!observer) window.addEventListener('resize', onResize);

    return () => {
      observer?.disconnect();
      if (!observer) window.removeEventListener('resize', onResize);
      mainChart.timeScale().unsubscribeVisibleTimeRangeChange(syncVolume);
      mainChart.timeScale().unsubscribeVisibleTimeRangeChange(syncSub);
      mainChart.timeScale().unsubscribeVisibleTimeRangeChange(notifyVisibleRangeChange);
      [mainChart, volChart, subChart].forEach(chart => chart.remove());
      container.innerHTML = '';
    };
  }, [data, height, subIndicator, maMode, maPeriods, zgSeries, showZgLines, onVisibleRangeChange]);

  return (
    <div>
      <div ref={containerRef} />
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 16, marginTop: 6, fontSize: 11, fontFamily: 'var(--font-mono)' }}>
        {subIndicator === 'kdj' && Object.entries(KDJ_COLORS).map(([key, color]) => (
          <span key={key} style={{ color }}>{key.toUpperCase()}</span>
        ))}
        {maMode === 'ma' ? maPeriods.map(p => (
          <span key={p} style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
            <span style={{ width: 16, height: 2, background: MA_COLORS[p], display: 'inline-block' }} />
            <span style={{ color: 'var(--muted)' }}>MA{p}</span>
          </span>
        )) : maMode === 'zg' ? (
          <>
            <span style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
              <span style={{ width: 16, height: 2, background: '#CBD5E1', display: 'inline-block' }} />
              <span style={{ color: 'var(--muted)' }}>白线</span>
            </span>
            <span style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
              <span style={{ width: 16, height: 2, background: '#F59E0B', display: 'inline-block' }} />
              <span style={{ color: 'var(--muted)' }}>黄线</span>
            </span>
          </>
        ) : null}
        <span style={{ display: 'flex', alignItems: 'center', gap: 4, marginLeft: 8 }}>
          <span style={{ width: 10, height: 10, background: '#EF4444', display: 'inline-block', borderRadius: 1 }} />
          <span style={{ color: 'var(--muted)' }}>涨</span>
        </span>
        <span style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
          <span style={{ width: 10, height: 10, background: '#10B981', display: 'inline-block', borderRadius: 1 }} />
          <span style={{ color: 'var(--muted)' }}>跌</span>
        </span>
      </div>
    </div>
  );
}
