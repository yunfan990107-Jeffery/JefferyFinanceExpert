import React from 'react';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, test, vi } from 'vitest';
import PaperHoldings from '../PaperHoldings';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

test('shows an independent simulation account and data readiness', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ data: {
    nav: 100000, cash: 100000, market_value: 0, total_return: 0, daily_return: null,
    curve: [], positions: [], orders: [], fills: [], task: { status: 'waiting_data' },
  } }) })));
  render(<PaperHoldings />);
  expect(await screen.findByText('等待量化数据')).toBeInTheDocument();
  expect(screen.getAllByText('¥100,000.00')).toHaveLength(2);
  expect(screen.getByText('暂无持仓')).toBeInTheDocument();
});

test('explains a settled zero-trade day and switches to historical actions', async () => {
  const account = { nav: 100000, cash: 100000, market_value: 0, total_return: 0, daily_return: 0,
    latest_session: '2026-11-10', curve: [{ day:'2026-11-09', nav:100000 }, { day:'2026-11-10', nav:100000 }],
    positions:[], orders:[], fills:[], task:{ status:'complete' } };
  const record = { recorded_at:'2026-11-10T18:52:51+08:00', next_open:'2026-11-11T09:30:00+08:00',
    screening:{ raw:336, cash:19, eligible:0 }, market:{ passed:false, above_ma20:.36, prior_ma20:.39 },
    orders:[], fills:[], attempts:[], decision:'market_blocked' };
  vi.stubGlobal('fetch', vi.fn(async url => ({ ok:true, json:async () => ({ data: url.endsWith('/paper-holdings')
    ? account : url.endsWith('/2026-11-10') ? { ...record, day:'2026-11-10' } : { ...record, day:'2026-11-09',
      fills:[{ts_code:'600000.SH',side:'sell',quantity:100,price:10}],
      attempts:[{ts_code:'600001.SH',side:'buy',status:'rejected',reject_reason:'limit_locked'}] } }) })));
  render(<PaperHoldings />);
  expect(await screen.findByText('大盘开仓条件未通过，未生成新买单。')).toBeInTheDocument();
  expect(screen.getByText(/原始信号 336 只/)).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText('日志日期'), { target: { value:'2026-11-09' } });
  expect(await screen.findByText(/600000.SH · 卖出/)).toBeInTheDocument();
  expect(screen.getByText(/涨跌停锁定/)).toBeInTheDocument();
});
