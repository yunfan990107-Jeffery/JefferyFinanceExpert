import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import QuantScreener from '../QuantScreener';
import QuantBacktest from '../QuantBacktest';
import QuantStockCompare from '../QuantStockCompare';
import QuantOverview from '../QuantOverview';
import { normalizedEquity } from '../../../components/quant/PlatformShared';

const definitions = [
  { id: 'strategy-one-d23', name: '策略一 · D23原版', status: 'frozen_research', version: 'd56-v2', definition_hash: 'abc', plugin: 'strategy_one', modules: { signal: '双上五现金价值', exit: '20日或止损' } },
  { id: 'double-five-template', name: '双上五模板', status: 'research_template', version: '2.0.0', definition_hash: 'def', plugin: 'declarative', modules: {}, spec: { factors: [], portfolio: { target_weight: .1 } } },
];

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal('fetch', vi.fn(async (url, options) => {
    let data;
    if (url.endsWith('/strategies')) data = definitions;
    else if (url.endsWith('/data-status')) data = { status: 'ready', latest_date: '2026-09-28' };
    else if (url.endsWith('/paper')) data = { status: 'frozen', prospective_records: 0, accounts: [] };
    else if (url.endsWith('/jobs') && options?.method === 'POST') data = { run_id: 'testjob', status: 'queued' };
    else if (url.endsWith('/jobs')) data = [];
    else if (url.endsWith('/testjob/result')) data = { kind: 'screen', reports: [{ signal_date: '2026-09-28', strategy: definitions[0], metadata: { market_allowed: true, market_reason: '低位宽度修复' }, candidates: [{ ts_code: '600000.SH', name: '浦发银行', rank: 1, rank_score: .8, close: 10, change_pct: 1, raw_hit: true, cash_hit: true }], warning: '候选不是订单' }] };
    else if (url.endsWith('/testjob')) data = { run_id: 'testjob', status: 'done', message: '计算完成' };
    else throw new Error('unexpected URL '+url);
    return { ok: true, json: async () => ({ data }) };
  }));
});

it('loads registered versions, submits real screening and preserves original rank', async () => {
  render(<QuantScreener />);
  await screen.findByRole('option', { name: '策略一 · D23原版' });
  expect(screen.queryByText('贵州茅台')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '运行策略选股' }));
  await screen.findByText('浦发银行');
  expect(screen.getByText('低位宽度修复')).toBeInTheDocument();
  const post = fetch.mock.calls.find(([, opts]) => opts?.method === 'POST');
  expect(JSON.parse(post[1].body)).toMatchObject({ kind: 'screen', strategy_ids: ['strategy-one-d23'], start: '2026-09-28', end: '2026-09-28' });
  expect(screen.getByText('0.8000')).toBeInTheDocument();
});

it('shows data unavailable rather than a successful empty screen', async () => {
  vi.stubGlobal('fetch', vi.fn(async url => ({ ok: true, json: async () => ({ data: url.endsWith('/strategies') ? definitions : { status: 'unavailable', message: '数据尚未就绪' } }) })));
  render(<QuantScreener />);
  await screen.findByText('数据尚未就绪');
  expect(screen.getByRole('button', { name: '运行策略选股' })).toBeDisabled();
});

it('research uses registered frozen version without fake performance or editable frozen rules', async () => {
  render(<QuantBacktest />);
  await screen.findByRole('option', { name: '策略一 · D23原版' });
  expect(screen.getByText('冻结研究版本')).toBeInTheDocument();
  expect(screen.queryByText('+38.20%')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '运行回测' })).toBeInTheDocument();
  expect(screen.queryByRole('textbox', { name: '策略 JSON' })).not.toBeInTheDocument();
});

it('single-stock comparison identifies a restricted-stock experiment, not portfolio or OOS evidence', async () => {
  render(<QuantStockCompare />);
  await screen.findByText('策略一 · D23原版');
  expect(screen.getByText(/不是策略一的组合收益/)).toBeInTheDocument();
  expect(screen.queryByText('贵州茅台')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '运行策略对比' })).toBeInTheDocument();
});

it('normalizes comparison curves rather than confusing different initial capitals with returns', () => {
  expect(normalizedEquity([{nav:1000000},{nav:1100000}])).toEqual([100,110.00000000000001]);
  expect(normalizedEquity([{nav:500000},{nav:550000}])).toEqual([100,110.00000000000001]);
  expect(normalizedEquity([])).toEqual([]);
});

it('overview uses the same registry and never opens the legacy writer-backed status endpoint', async () => {
  render(<QuantOverview onNavigate={() => {}} />);
  await screen.findByText('策略一 · D23原版');
  expect(fetch.mock.calls.some(([url]) => url==='/api/quant/data/status')).toBe(false);
  expect(screen.getByText('2 个')).toBeInTheDocument();
});
