import React, { useEffect, useRef } from 'react';
import { createChart } from 'lightweight-charts';
import { calcMACD, calcKDJ } from '../indicators';

const MA_COLORS = { 5: '#9CA3AF', 10: '#F59E0B', 20: '#3B82F6', 60: '#8B5CF6' };
const MA_PERIODS = [5, 10, 20, 60];

export default function KlineChart({ data, height = 400, subIndicator = 'macd' }) {
  const containerRef = useRef(null);

  useEffect(() => {
    if (!containerRef.current || !data?.length) return;
    containerRef.current.innerHTML = '';

    const h = height;
    const cd = data.map(d => ({ time: d.date, open: d.open, high: d.high, low: d.low, close: d.close }));
    const vd = data.map(d => ({
      time: d.date, value: d.volume || 0,
      color: d.close >= d.open ? 'rgba(16,185,129,0.5)' : 'rgba(239,68,68,0.5)'
    }));

    // Main chart: candlesticks + MA lines
    const mainChart = createChart(containerRef.current, {
      layout: { background: { color: 'transparent' }, textColor: '#8892A8' },
      grid: { vertLines: { color: 'rgba(99,130,255,0.06)' }, horzLines: { color: 'rgba(99,130,255,0.06)' } },
      crosshair: { mode: 1, vertLine: { color: 'rgba(99,130,255,0.3)', style: 2, labelBackgroundColor: '#1a1f35' }, horzLine: { color: 'rgba(99,130,255,0.3)', style: 2, labelBackgroundColor: '#1a1f35' } },
      rightPriceScale: { borderColor: 'rgba(99,130,255,0.15)', autoScale: true, scaleMargins: { top: 0.05, bottom: 0.05 } },
      timeScale: { borderColor: 'rgba(99,130,255,0.15)', timeVisible: false, barSpacing: 8, minBarSpacing: 2, rightOffset: 5 },
      width: containerRef.current.clientWidth,
      height: Math.round(h * 0.60),
    });
    mainChart.timeScale().applyOptions({ fixLeftEdge: true, fixRightEdge: true });
    mainChart.addCandlestickSeries({
      upColor: '#10B981', downColor: '#EF4444',
      borderUpColor: '#10B981', borderDownColor: '#EF4444',
      wickUpColor: '#10B981', wickDownColor: '#EF4444'
    }).setData(cd);

    // MA lines
    MA_PERIODS.forEach(p => {
      const maVals = [];
      for (let i = p - 1; i < data.length; i++) {
        let sum = 0;
        for (let j = i - p + 1; j <= i; j++) sum += data[j].close;
        maVals.push({ time: data[i].date, value: sum / p });
      }
      if (maVals.length) mainChart.addLineSeries({ color: MA_COLORS[p], lineWidth: 1, lastValueVisible: false }).setData(maVals);
    });

    // Volume sub-chart
    const volDiv = document.createElement('div');
    volDiv.style.cssText = `width:100%;height:${Math.round(h * 0.15)}px`;
    containerRef.current.appendChild(volDiv);
    const volChart = createChart(volDiv, {
      layout: { background: { color: 'transparent' }, textColor: '#8892A8' },
      grid: { vertLines: { color: 'rgba(99,130,255,0.06)' }, horzLines: { color: 'rgba(99,130,255,0.06)' } },
      crosshair: { mode: 1, vertLine: { color: 'rgba(99,130,255,0.2)', style: 2 }, horzLine: { visible: false } },
      rightPriceScale: { borderColor: 'rgba(99,130,255,0.15)', scaleMargins: { top: 0, bottom: 0 }, visible: false },
      timeScale: { visible: false, barSpacing: 8, minBarSpacing: 2 },
      handleScroll: false, handleScale: false,
    });
    volChart.timeScale().applyOptions({ fixLeftEdge: true, fixRightEdge: true });
    volChart.addHistogramSeries({ priceFormat: { type: 'volume' }, priceScaleId: '' }).setData(vd);
    mainChart.timeScale().subscribeVisibleTimeRangeChange(range => {
      if (range) volChart.timeScale().setVisibleRange(range);
    });

    // MACD/KDJ sub-chart
    const subDiv = document.createElement('div');
    subDiv.style.cssText = `width:100%;height:${Math.round(h * 0.25)}px`;
    containerRef.current.appendChild(subDiv);
    const subChart = createChart(subDiv, {
      layout: { background: { color: 'rgba(0,0,0,0.15)' }, textColor: '#8892A8' },
      grid: { vertLines: { color: 'rgba(99,130,255,0.06)' }, horzLines: { color: 'rgba(99,130,255,0.06)' } },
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
      subChart.addLineSeries({ color: '#3B82F6', lineWidth: 1 }).setData(
        subData.dif.map((v, i) => v != null ? { time: data[i].date, value: v } : null).filter(Boolean));
      subChart.addLineSeries({ color: '#F59E0B', lineWidth: 1 }).setData(
        subData.dea.map((v, i) => v != null ? { time: data[i].date, value: v } : null).filter(Boolean));
      subChart.addHistogramSeries({ priceScaleId: '' }).setData(
        subData.macd.map((v, i) => v != null ? { time: data[i].date, value: v, color: v >= 0 ? 'rgba(16,185,129,0.6)' : 'rgba(239,68,68,0.6)' } : null).filter(Boolean));
    } else if (subIndicator === 'kdj' && subData) {
      subChart.addLineSeries({ color: '#3B82F6', lineWidth: 1 }).setData(
        subData.k.map((v, i) => v != null ? { time: data[i].date, value: v } : null).filter(Boolean));
      subChart.addLineSeries({ color: '#F59E0B', lineWidth: 1 }).setData(
        subData.d.map((v, i) => v != null ? { time: data[i].date, value: v } : null).filter(Boolean));
      subChart.addLineSeries({ color: '#8B5CF6', lineWidth: 1 }).setData(
        subData.j.map((v, i) => v != null ? { time: data[i].date, value: v } : null).filter(Boolean));
    }

    mainChart.timeScale().fitContent();

    return () => { containerRef.current && (containerRef.current.innerHTML = ''); };
  }, [data, height, subIndicator]);

  return <div ref={containerRef} />;
}
