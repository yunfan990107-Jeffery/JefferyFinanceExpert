import React, { useEffect, useRef } from 'react';
import { createChart, LineStyle } from 'lightweight-charts';
import { calcMACD, calcKDJ } from '../indicators';

const MA_COLORS = { 5: '#9CA3AF', 10: '#F59E0B', 20: '#3B82F6', 60: '#8B5CF6' };
const MA_PERIODS = [5, 10, 20, 60];

export default function KlineChart({
  data,
  height = 700,
  subIndicator = 'macd',
  maMode = 'ma',
  zgSeries = null,
  showZgLines = false,
}) {
  const containerRef = useRef(null);

  useEffect(() => {
    if (!containerRef.current || !data?.length) return;
    containerRef.current.innerHTML = '';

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

    // Moving averages remain available to legacy callers. Z Ge lines are only
    // drawn from the backend's canonical series; never approximate them here.
    if (maMode === 'ma') {
      MA_PERIODS.forEach(p => {
        const maVals = [];
        for (let i = p - 1; i < data.length; i++) {
          let sum = 0;
          for (let j = i - p + 1; j <= i; j++) sum += data[j].close;
          maVals.push({ time: data[i].date, value: sum / p });
        }
        if (maVals.length) {
          const s = mainChart.addLineSeries({ color: MA_COLORS[p], lineWidth: 2, lastValueVisible: false, priceLineVisible: false });
          s.applyOptions({ lineStyle: 0, priceLineVisible: false });
          s.setData(maVals);
        }
      });
    }
    if (showZgLines && zgSeries) {
      const usable = points => (points || []).filter(point => Number.isFinite(Number(point.value)));
      const white = mainChart.addLineSeries({ color: '#CBD5E1', lineWidth: 2, lastValueVisible: false, priceLineVisible: false });
      white.setData(usable(zgSeries.white_line));
      const yellow = mainChart.addLineSeries({ color: '#F59E0B', lineWidth: 2, lastValueVisible: false, priceLineVisible: false });
      yellow.setData(usable(zgSeries.yellow_line));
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
    mainChart.timeScale().subscribeVisibleTimeRangeChange(range => {
      if (range) volChart.timeScale().setVisibleRange(range);
    });

    // MACD/KDJ sub-chart
    const subDiv = document.createElement('div');
    subDiv.style.cssText = `width:100%;height:${Math.round(h * 0.18)}px`;
    containerRef.current.appendChild(subDiv);
    const subChart = createChart(subDiv, {
      layout: { background: { color: '#FFFFFF' }, textColor: '#8892A8', attributionLogo: false },
      grid: { vertLines: { visible: false }, horzLines: { color: 'rgba(99,130,255,0.03)' } },
      crosshair: { mode: 1, vertLine: { color: 'rgba(99,130,255,0.2)', style: 2 }, horzLine: { visible: false } },
      rightPriceScale: { borderColor: 'rgba(99,130,255,0.15)' },
      timeScale: { visible: false, barSpacing: 8, minBarSpacing: 2 },
      handleScroll: false, handleScale: false,
    });
    subChart.timeScale().applyOptions({ fixLeftEdge: true, fixRightEdge: true });
    mainChart.timeScale().subscribeVisibleTimeRangeChange(range => {
      if (range) subChart.timeScale().setVisibleRange(range);
    });

    const subData = subIndicator === 'macd' ? calcMACD(data) : calcKDJ(data);
    if (subIndicator === 'macd' && subData) {
      const s1 = subChart.addLineSeries({ color: '#3B82F6', lineWidth: 1 }); s1.applyOptions({ lineStyle: 0, priceLineVisible: false });
      s1.setData(subData.dif.map((v, i) => v != null ? { time: data[i].date, value: v } : null).filter(Boolean));
      const s2 = subChart.addLineSeries({ color: '#F59E0B', lineWidth: 1 }); s2.applyOptions({ lineStyle: 0, priceLineVisible: false });
      s2.setData(subData.dea.map((v, i) => v != null ? { time: data[i].date, value: v } : null).filter(Boolean));
      subChart.addHistogramSeries({ priceScaleId: '', priceLineVisible: false }).setData(
        subData.macd.map((v, i) => v != null ? { time: data[i].date, value: v, color: v >= 0 ? 'rgba(239,68,68,0.6)' : 'rgba(16,185,129,0.6)' } : null).filter(Boolean));
    } else if (subIndicator === 'kdj' && subData) {
      const s1 = subChart.addLineSeries({ color: '#3B82F6', lineWidth: 1 }); s1.applyOptions({ lineStyle: 0, priceLineVisible: false });
      s1.setData(subData.k.map((v, i) => v != null ? { time: data[i].date, value: v } : null).filter(Boolean));
      const s2 = subChart.addLineSeries({ color: '#F59E0B', lineWidth: 1 }); s2.applyOptions({ lineStyle: 0, priceLineVisible: false });
      s2.setData(subData.d.map((v, i) => v != null ? { time: data[i].date, value: v } : null).filter(Boolean));
      const s3 = subChart.addLineSeries({ color: '#8B5CF6', lineWidth: 1 }); s3.applyOptions({ lineStyle: 0, priceLineVisible: false });
      s3.setData(subData.j.map((v, i) => v != null ? { time: data[i].date, value: v } : null).filter(Boolean));
    }

    mainChart.timeScale().fitContent();

    return () => { containerRef.current && (containerRef.current.innerHTML = ''); };
  }, [data, height, subIndicator, maMode, zgSeries, showZgLines]);

  return (
    <div>
      <div ref={containerRef} />
      <div style={{ display: 'flex', gap: 16, marginTop: 6, fontSize: 11, fontFamily: 'var(--font-mono)' }}>
        {maMode === 'ma' && !showZgLines ? MA_PERIODS.map(p => (
          <span key={p} style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
            <span style={{ width: 16, height: 2, background: MA_COLORS[p], display: 'inline-block' }} />
            <span style={{ color: 'var(--muted)' }}>MA{p}</span>
          </span>
        )) : showZgLines && zgSeries ? (
          <>
            <span style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
              <span style={{ width: 16, height: 2, background: '#E5E7EB', display: 'inline-block' }} />
              <span style={{ color: 'var(--muted)' }}>白线</span>
            </span>
            <span style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
              <span style={{ width: 16, height: 2, background: '#FCD34D', display: 'inline-block' }} />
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
