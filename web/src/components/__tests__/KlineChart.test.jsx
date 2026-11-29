import React from 'react';
import { render, screen, cleanup } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import KlineChart from '../KlineChart';
import { calcKDJ } from '../../indicators';

const mock = vi.hoisted(() => ({ charts: [], observer: null }));
vi.mock('lightweight-charts', () => ({
  LineStyle: {},
  createChart: vi.fn(() => {
    const lines = [];
    const scale = { applyOptions: vi.fn(), subscribeVisibleTimeRangeChange: vi.fn(),
      unsubscribeVisibleTimeRangeChange: vi.fn(), fitContent: vi.fn(),
      getVisibleRange: () => ({ from: '2026-01-01', to: '2026-01-30' }), setVisibleRange: vi.fn() };
    const series = options => { const s = { options, setData: vi.fn(), applyOptions: vi.fn() }; lines.push(s); return s; };
    const chart = { lines, timeScale: () => scale, addLineSeries: vi.fn(series),
      addCandlestickSeries: vi.fn(series), addHistogramSeries: vi.fn(series),
      remove: vi.fn(), applyOptions: vi.fn() };
    mock.charts.push(chart);
    return chart;
  }),
}));

const data = Array.from({ length: 30 }, (_, i) => ({ date: `2026-01-${String(i + 1).padStart(2, '0')}`,
  open: 10 + i, high: 12 + i, low: 9 + i, close: 11 + i, volume: i * 10 }));
beforeEach(() => {
  mock.charts = [];
  global.ResizeObserver = class {
    constructor(callback) { this.callback = callback; this.observe = vi.fn(); this.disconnect = vi.fn(); mock.observer = this; }
  };
});
afterEach(cleanup);

it('plots every K/D/J value from the existing indicator and always plots volume', () => {
  render(<KlineChart data={data} subIndicator="kdj" />);
  const sub = mock.charts[2];
  const expected = calcKDJ(data);
  ['k', 'd', 'j'].forEach(key => {
    const line = sub.lines.find(item => item.options.title === key.toUpperCase());
    expect(line, `missing ${key} series`).toBeDefined();
    expect(line.setData).toHaveBeenCalledWith(expected[key].flatMap((value, i) => value == null ? [] : [{ time: data[i].date, value }]));
  });
  expect(mock.charts[1].addHistogramSeries).toHaveBeenCalledOnce();
  expect(screen.getByText('K')).toBeInTheDocument();
  expect(screen.getByText('D')).toBeInTheDocument();
  expect(screen.getByText('J')).toBeInTheDocument();
});

it('resizes every pane and disposes charts plus observer on rerender and unmount', () => {
  const { rerender, unmount } = render(<KlineChart data={data} subIndicator="kdj" />);
  const first = [...mock.charts], observer = mock.observer;
  observer.callback([{ contentRect: { width: 480 } }]);
  first.forEach(chart => expect(chart.applyOptions).toHaveBeenCalledWith({ width: 480 }));
  rerender(<KlineChart data={data} subIndicator="macd" />);
  first.forEach(chart => expect(chart.remove).toHaveBeenCalledOnce());
  expect(observer.disconnect).toHaveBeenCalledOnce();
  unmount();
  mock.charts.slice(3).forEach(chart => expect(chart.remove).toHaveBeenCalledOnce());
});

it('uses canonical server yellow and white lines when supplied', () => {
  const zgSeries = { white_line: [{ time: data[0].date, value: 77 }], yellow_line: [{ time: data[0].date, value: 88 }] };
  render(<KlineChart data={data} maMode="zg" zgSeries={zgSeries} />);
  expect(mock.charts[0].lines[1].setData).toHaveBeenCalledWith(zgSeries.white_line);
  expect(mock.charts[0].lines[2].setData).toHaveBeenCalledWith(zgSeries.yellow_line);
});
