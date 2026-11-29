import React from 'react';
import { fireEvent, render, screen, waitFor, cleanup } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import RecommendationCharts from '../RecommendationCharts';

const mock = vi.hoisted(() => ({ props: null }));
vi.mock('../../../components/KlineChart', () => ({ default: props => {
  mock.props = props;
  return <button onClick={() => props.onVisibleRangeChange({ from: '2026-11-12', to: '2026-11-13' })}>图表范围</button>;
} }));
const pick = { id: 'report-000001.SZ', ts_code: '000001.SZ', name: '平安银行', asset_type: 'stock' };
const chart = { status: 'available', ts_code: pick.ts_code, kline: [{ date: '2026-11-13' }],
  chart: { brick: [{ time: '2026-11-11', value: 2 }, { time: '2026-11-12', value: 4 }, { time: '2026-11-13', value: 3 }] },
  source: 'quant.duckdb/raw_daily', as_of: '2026-11-13', adjustment_label: '未复权原始价格',
  warnings: ['当前走势，非当时截图'], stale: false, volume_unit: '手' };
beforeEach(() => { global.fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ data: chart }) }); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it('loads the bound record, defaults to KDJ with volume, and links the brick range', async () => {
  const { container } = render(<RecommendationCharts pick={pick} />);
  expect(screen.getByRole('status')).toHaveTextContent('加载');
  await screen.findByText('图表范围');
  expect(fetch.mock.calls[0][0]).toBe('/api/daily-picks/recommendations/report-000001.SZ/chart?days=250');
  expect(mock.props.subIndicator).toBe('kdj');
  expect(mock.props.maPeriods).toEqual([5,20,60]);
  expect(screen.getByText(/成交量.*手/)).toBeInTheDocument();
  expect(screen.getByText(/2026-11-13/)).toBeInTheDocument();
  expect(screen.getByText('当前走势，非当时截图')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'MACD' }));
  expect(mock.props.subIndicator).toBe('macd');
  fireEvent.click(screen.getByRole('button', { name: '黄白线' }));
  expect(mock.props.maMode).toBe('zg');
  fireEvent.click(screen.getByText('图表范围'));
  expect([...container.querySelectorAll('[data-brick-time]')].map(x => x.dataset.brickTime)).toEqual(['2026-11-12','2026-11-13']);
});

it('shows insufficient history and failed requests without drawing invented data', async () => {
  fetch.mockResolvedValueOnce({ ok: true, json: async () => ({ data: { status: 'insufficient', message: '仅有 50 根，需要 120 根', warnings: [] } }) });
  const { rerender } = render(<RecommendationCharts pick={pick} />);
  await screen.findByText('仅有 50 根，需要 120 根');
  expect(screen.queryByText('图表范围')).toBeNull();
  fetch.mockRejectedValueOnce(new Error('secret-api-token'));
  rerender(<RecommendationCharts pick={{ ...pick, id: 'other-record' }} />);
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('行情加载失败'));
  expect(screen.queryByText(/secret-api-token/)).toBeNull();
});
