import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import QuantOverview from '../QuantOverview';
import QuantBacktest from '../QuantBacktest';
import QuantScreener from '../QuantScreener';
import QuantStockCompare from '../QuantStockCompare';

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
    ok: true,
    json: async () => ({ data_version: '20260827', has_token: true }),
  }));
});

describe('量化交易系统页面', () => {
  it('系统概览展示研究闭环和真实数据状态', async () => {
    render(<QuantOverview onNavigate={() => {}} />);

    expect(screen.getByText('先验证策略，再寻找机会')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText('20260827')).toBeInTheDocument());
    expect(screen.getByText('策略回测研究')).toBeInTheDocument();
    expect(screen.getByText('策略选股')).toBeInTheDocument();
    expect(screen.getByText('单股策略对比')).toBeInTheDocument();
  });

  it('回测页明确区分预览结果和真实回测', () => {
    render(<QuantBacktest />);

    expect(screen.getByRole('button', { name: '运行已发布策略' })).toBeInTheDocument();
    expect(screen.getByText(/下方曲线和指标用于确认页面结构/)).toBeInTheDocument();
    expect(screen.getByText('卖出条件 · Z 哥体系')).toBeInTheDocument();
    expect(screen.getByText('黄线破位')).toBeInTheDocument();
    expect(screen.getByText('砖型转绿')).toBeInTheDocument();
    expect(screen.getByText('滴滴止损')).toBeInTheDocument();
    expect(screen.getByText('S1 / S2')).toBeInTheDocument();
    expect(screen.getByText('放飞与 BBI')).toBeInTheDocument();
    expect(screen.getByText('信号 K 线止损缓冲')).toBeInTheDocument();
  });

  it('调整策略参数后标记为草案并阻止错误参数回测', () => {
    render(<QuantBacktest />);

    fireEvent.click(screen.getByText('B1'));
    expect(screen.getByText('实验草案')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '草案待发布' })).toBeDisabled();
    expect(screen.getByText(/参数化草案 API 接入前/)).toBeInTheDocument();
  });

  it('策略选股只在用户加载后展示示例候选', () => {
    render(<QuantScreener />);

    expect(screen.queryByText('贵州茅台')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '加载界面示例' }));
    expect(screen.getByText('贵州茅台')).toBeInTheDocument();
    expect(screen.getByText('信号于收盘后形成；页面本身不创建交易订单。')).toBeInTheDocument();
  });

  it('单股页面展示多策略稳健性对比而非只展示胜率', () => {
    render(<QuantStockCompare />);

    fireEvent.click(screen.getByRole('button', { name: '加载对比示例' }));
    expect(screen.getByText('稳定性优先，不以单一胜率排序')).toBeInTheDocument();
    expect(screen.getByText(/只有在交易次数和样本外窗口满足门槛/)).toBeInTheDocument();
  });
});
