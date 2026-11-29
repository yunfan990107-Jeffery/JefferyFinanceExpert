import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import { apiFetch } from '../../api';
import Research from '../Research';

vi.mock('../../api', () => ({ apiFetch: vi.fn(), apiRequest: vi.fn().mockResolvedValue(null) }));
vi.mock('../../components/KlineChart', () => ({
  default: ({ data, maMode }) => <div>{data[0].date} · {maMode}</div>,
}));
vi.mock('../../components/research/BrickChart', () => ({ default: () => null }));
vi.mock('../../components/WatchToggleButton', () => ({ default: () => null }));

it('loads month candles into the chart and keeps daily overlays on the daily view', async () => {
  apiFetch.mockImplementation(async url => {
    if (!url.includes('/kline/')) return null;
    const date = url.includes('period=month') ? '2026-01-30' : '2026-01-04';
    return [{ date, open: 10, high: 12, low: 8, close: 11, volume: 1000 }];
  });
  const user = userEvent.setup();
  render(<Research />);
  await user.type(screen.getByPlaceholderText('例如 600519 或 贵州茅台'), '600519');
  await user.click(screen.getByRole('button', { name: '查看个股' }));
  await screen.findByText('2026-01-04 · zg');
  await user.click(screen.getByRole('button', { name: '月线' }));

  await screen.findByText('2026-01-30 · ma');
  expect(apiFetch).toHaveBeenCalledWith('/api/stock/kline/600519?days=48&period=month');
  expect(screen.getByRole('button', { name: '月线' })).toHaveAttribute('aria-pressed', 'true');
  expect(screen.queryByRole('button', { name: '黄白线' })).toBeNull();
});
