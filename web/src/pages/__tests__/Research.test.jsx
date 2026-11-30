import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import { apiFetch, apiRequest } from '../../api';
import Research from '../Research';

vi.mock('../../api', () => ({ apiFetch: vi.fn(), apiRequest: vi.fn().mockResolvedValue(null) }));
vi.mock('../../components/KlineChart', () => ({
  default: ({ data, maMode }) => <div>{data[0].date} · {maMode}</div>,
}));
vi.mock('../../components/research/BrickChart', () => ({ default: () => null }));
vi.mock('../../components/WatchToggleButton', () => ({ default: () => null }));

it('loads month candles into the chart and keeps daily overlays on the daily view', async () => {
  apiFetch.mockResolvedValue(null);
  apiRequest.mockImplementation(async url => {
    if (!url.includes('/kline/')) return null;
    const date = '2026-11-27';
    const day = !url.includes('period=month');
    return {
      data: [{ date, open: 10, high: 12, low: 8, close: 11, volume: 1000 }],
      as_of: date, source: 'quant.duckdb/raw_daily', adjustment: 'unadjusted', last_bar_closed: day,
    };
  });
  const user = userEvent.setup();
  render(<Research />);
  await user.type(screen.getByPlaceholderText('例如 600519 或 贵州茅台'), '600519');
  await user.click(screen.getByRole('button', { name: '查看个股' }));
  await screen.findByText('2026-11-27 · zg');
  expect(screen.getByText('最后一根已收盘')).toBeInTheDocument();
  expect(screen.getByText('截至 2026-11-27')).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '月线' }));

  await screen.findByText('2026-11-27 · ma');
  expect(apiRequest).toHaveBeenCalledWith('/api/stock/kline/600519?days=48&period=month', { preserveEnvelope: true });
  expect(screen.getByRole('button', { name: '月线' })).toHaveAttribute('aria-pressed', 'true');
  expect(screen.getByText('最后一根未收盘或待补行情')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '黄白线' })).toBeNull();
});

it('shows local fallback, stale data and incomplete history together', async () => {
  apiFetch.mockResolvedValue(null);
  apiRequest.mockImplementation(async url => url.includes('/kline/') ? {
    data: [{ date: '2026-08-27', open: 10, high: 12, low: 8, close: 11, volume: 1000 }],
    as_of: '2026-08-27', source: 'market_data.sqlite/kline_cache', adjustment: 'qfq',
    status: 'insufficient', requested_bars: 500, freshness: 'behind_market',
    last_bar_closed: null, fallback_reason: 'primary_unavailable', diagnosis: 'sync_failed',
  } : null);
  const user = userEvent.setup();
  render(<Research />);
  await user.type(screen.getByPlaceholderText('例如 600519 或 贵州茅台'), '600900');
  await user.click(screen.getByRole('button', { name: '查看个股' }));
  await screen.findByText('旧行情缓存');
  expect(screen.getByText('前复权')).toBeInTheDocument();
  expect(screen.getByText('最后一根收盘状态待核实')).toBeInTheDocument();
  expect(screen.getByText('历史仅 1 根，少于请求的 500 根')).toBeInTheDocument();
  expect(screen.getByText(/主行情同步失败/)).toBeInTheDocument();
});
