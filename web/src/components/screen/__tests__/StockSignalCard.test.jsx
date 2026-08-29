import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import StockSignalCard from '../StockSignalCard';
import StockSignalModal from '../StockSignalModal';

vi.mock('../../KlineChart', () => ({
  default: ({ maMode, maPeriods }) => (
    <div
      data-testid="kline-chart"
      data-ma-mode={maMode}
      data-ma-periods={maPeriods?.join(',')}
    >
      K 线图
    </div>
  ),
}));

vi.mock('../../research/BrickChart', () => ({
  default: () => <div>砖型图</div>,
}));

const stock = {
  code: '600000',
  name: '示例股份',
  industry: '银行',
  concepts: '高股息|国企改革',
  close: 10.2,
  pct_chg: 1.25,
  turnover: 0.83,
  total_mv: 44600000000,
  date: '2026-08-10',
  rules: ['B1', '红砖'],
  scores: { B1: 4, 红砖: 1 },
  details: { B1: '4/5', 红砖: '绿转红' },
};

const detail = {
  code: '600000',
  quality_score: 83,
  passed_dimensions: 10,
  status: '重点关注',
  summary: '白线在黄线上方 · 收盘距黄线 +1.2% · J=12.0（极度超卖） · 红砖 72.0',
  metrics: {
    close: 10.2,
    pct_change: 1.25,
    white_line: 10.01,
    yellow_line: 9.98,
    distance_yellow_pct: 2.2,
    low_60d: 8.8,
    change_60d_pct: 12.4,
    volume_ratio: 0.65,
    turnover: 0.83,
    j: 12.0,
    macd: '金叉',
    brick_label: '红砖 72.0',
    dual_bull: true,
  },
  signal_quality: [
    { key: 'trend', label: '多空趋势', value: '多头', judgment: '白线高于黄线', tone: 'positive' },
  ],
  position: [
    { key: 'distance_yellow', label: '距黄线', value: '+2.2%', judgment: '黄线支撑参考', tone: 'positive' },
  ],
  dimensions: Array.from({ length: 12 }, (_, index) => ({
    key: `d${index}`,
    label: `${index + 1}. 维度条件`,
    passed: index < 10,
    value: index < 10 ? '满足' : '未满足',
  })),
};


it('shows a dense preview card with real signal fields', async () => {
  const onOpen = vi.fn();
  render(<StockSignalCard stock={stock} detail={detail} rank={1} onOpen={onOpen} />);

  expect(screen.getByText('示例股份')).toBeInTheDocument();
  expect(screen.getByText('重点关注')).toBeInTheDocument();
  expect(screen.getByText('综合质量')).toBeInTheDocument();
  expect(screen.getByText('10/12')).toBeInTheDocument();
  expect(screen.getByText('83')).toBeInTheDocument();

  await userEvent.click(screen.getByRole('button', { name: '查看示例股份详情' }));
  expect(onOpen).toHaveBeenCalledOnce();
});


it('renders the detail dialog and closes it with Escape', () => {
  const onClose = vi.fn();
  render(
    <StockSignalModal
      stock={stock}
      detail={detail}
      klineData={[{ date: '2026-08-10', open: 10, high: 10.4, low: 9.9, close: 10.2, volume: 1000 }]}
      zgData={{ chart: { brick: [] } }}
      loading={false}
      onClose={onClose}
    />,
  );

  expect(screen.getByRole('dialog', { name: '示例股份技术详情' })).toBeInTheDocument();
  expect(screen.getByText('关键价位')).toBeInTheDocument();
  expect(screen.getByText('信号质量')).toBeInTheDocument();
  expect(screen.getByText('12 维度逐条明细')).toBeInTheDocument();
  expect(screen.getAllByText(/维度条件/)).toHaveLength(12);

  fireEvent.keyDown(document, { key: 'Escape' });
  expect(onClose).toHaveBeenCalledOnce();
});

it('switches the detail chart between Z lines and MA5/20/60', async () => {
  render(
    <StockSignalModal
      stock={stock}
      detail={detail}
      klineData={[{ date: '2026-08-10', open: 10, high: 10.4, low: 9.9, close: 10.2, volume: 1000 }]}
      zgData={{ chart: { brick: [] } }}
      loading={false}
      onClose={() => {}}
    />,
  );

  const chart = screen.getByTestId('kline-chart');
  expect(screen.getByRole('group', { name: '主图均线' })).toBeInTheDocument();
  expect(chart).toHaveAttribute('data-ma-mode', 'zg');

  await userEvent.click(screen.getByRole('button', { name: 'MA5/20/60' }));

  expect(chart).toHaveAttribute('data-ma-mode', 'ma');
  expect(chart).toHaveAttribute('data-ma-periods', '5,20,60');
});
