import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import Dashboard from '../Dashboard';
import { apiFetch } from '../../api';

vi.mock('../../api', () => ({ apiFetch: vi.fn() }));
vi.mock('../../components/KlineChart', () => ({ default: () => <div>K线测试图</div> }));

const cached = items => ({ status: items.length ? 'cached' : 'empty', items, checked_at: '2026-11-15T10:00:00+08:00' });

beforeEach(() => {
  vi.clearAllMocks();
  apiFetch.mockImplementation(path => Promise.resolve(path === '/api/portfolio' ? { positions: [] } : cached([])));
});
afterEach(() => vi.unstubAllGlobals());

it('highlights stale dates without claiming that checking refreshed the quotes',async()=>{
  const clock=vi.spyOn(Date,'now').mockReturnValue(Date.parse('2026-11-15T10:00:00+08:00'));
  apiFetch.mockImplementation(path=>Promise.resolve(path==='/api/dashboard/indices'?cached([
    {name:'上证指数',code:'000001',close:102,market:'A股',quote_date:'2026-08-27'},
  ]):path==='/api/portfolio'?{positions:[]}:cached([])));
  render(<Dashboard onNavigate={vi.fn()}/>);
  expect(await screen.findByText(/部分行情已超过 7 个自然日/)).toBeInTheDocument();
  clock.mockRestore();
});

it('mount and refresh only read cached news and never start research or syncing', async () => {
  render(<Dashboard onNavigate={vi.fn()} />);
  await waitFor(() => expect(screen.getByRole('button', { name: '刷新页面' })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: '刷新页面' }));
  await waitFor(() => expect(apiFetch.mock.calls.filter(([path]) => path === '/api/dashboard/news')).toHaveLength(2));
  expect(apiFetch.mock.calls.every(([path]) => ['/api/dashboard/indices', '/api/dashboard/news', '/api/portfolio'].includes(path))).toBe(true);
  expect(screen.getByText(/暂无指数缓存/)).toBeInTheDocument();
  expect(screen.getByText(/暂无已存要闻/)).toBeInTheDocument();
  expect(screen.queryByText('4,027')).not.toBeInTheDocument();
  expect(screen.queryByText('半导体')).not.toBeInTheDocument();
});

it('starts with loading instead of sample prices', async () => {
  apiFetch.mockReturnValue(new Promise(() => {}));
  render(<Dashboard onNavigate={vi.fn()} />);
  expect(screen.getByText(/正在读取指数缓存/)).toBeInTheDocument();
  expect(screen.queryByText('4,027')).not.toBeInTheDocument();
});

it('renders actual cached close and quote date separately from last check and preserves chart and holdings', async () => {
  apiFetch.mockImplementation(path => {
    if (path === '/api/dashboard/indices') return Promise.resolve(cached([
      { name: '上证指数', code: '000001', close: 102, change_pct: 2, market: 'A股', quote_date: '2026-11-13' },
    ]));
    if (path.startsWith('/api/dashboard/kline/')) return Promise.resolve(cached([
      { date: '2026-11-13', open: 100, high: 104, low: 99, close: 102, volume: 1200 },
    ]));
    if (path === '/api/portfolio') return Promise.resolve({ positions: [{ name: '测试持仓', pnl_pct: 1.5 }] });
    return Promise.resolve(cached([{ title: '已存要闻样本', source: '公开来源', published_at: '2026-11-12' }]));
  });
  render(<Dashboard onNavigate={vi.fn()} />);
  expect(await screen.findByText('102')).toBeInTheDocument();
  expect(screen.getByText('行情截至：2026-11-13')).toBeInTheDocument();
  expect(screen.getByText(/最近检查：/)).toHaveTextContent('2026');
  expect(await screen.findByText('K线测试图')).toBeInTheDocument();
  expect(screen.getByText('测试持仓')).toBeInTheDocument();
  expect(screen.getByText('已存要闻样本')).toBeInTheDocument();
});

it('clears old quotes and chart after refresh failure and shows explicit errors', async () => {
  let failed = false;
  apiFetch.mockImplementation(path => {
    if (failed) return Promise.resolve(null);
    if (path === '/api/dashboard/indices') return Promise.resolve(cached([
      { code: '000001', name: '上证指数', close: 102, change_pct: null, market: 'A股', quote_date: null },
    ]));
    if (path.startsWith('/api/dashboard/kline/')) return Promise.resolve(cached([{ date: '2026-11-13', close: 102 }]));
    return Promise.resolve(path === '/api/portfolio' ? { positions: [] } : cached([]));
  });
  render(<Dashboard onNavigate={vi.fn()} />);
  expect(await screen.findByText('102')).toBeInTheDocument();
  expect(screen.getByText('行情日期未知')).toBeInTheDocument();
  failed = true;
  fireEvent.click(screen.getByRole('button', { name: '刷新页面' }));
  expect(await screen.findByText(/指数缓存读取失败/)).toBeInTheDocument();
  expect(screen.queryByText('102')).not.toBeInTheDocument();
  expect(screen.queryByText('K线测试图')).not.toBeInTheDocument();
  expect(screen.getByText(/要闻缓存读取失败/)).toBeInTheDocument();
});

it('labels the explicit sync as AI work and reports start failure without claiming success', async () => {
  const fetch = vi.fn().mockResolvedValue({ ok: false });
  vi.stubGlobal('fetch', fetch);
  render(<Dashboard onNavigate={vi.fn()} />);
  await waitFor(() => expect(screen.getByRole('button', { name: '刷新页面' })).toBeEnabled());
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '同步数据（含 AI）' }));
  expect(await screen.findByText('同步启动失败，请重试。')).toBeInTheDocument();
  expect(screen.queryByText('✓ 更新完成')).not.toBeInTheDocument();
  expect(fetch).toHaveBeenCalledWith('/api/sync/start', { method: 'POST' });
});
