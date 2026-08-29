import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import News from '../News';
import { apiFetch, apiRequest } from '../../api';

vi.mock('../../api', () => ({ apiFetch: vi.fn(), apiRequest: vi.fn() }));

const overview = {
  macro: {
    headline: '海外流动性偏紧，A股结构性分化',
    confidence: 78,
    market_regime: '震荡分化',
    china_summary: '国内需求温和修复。',
    us_summary: '美国就业仍有韧性。',
    transmission_paths: [{
      cause: '美国非农偏强', channel: '推迟降息并抬升美债收益率',
      assets: ['A股科技', '人民币'], direction: '短期承压', horizon: '1-2周',
    }],
    asset_impacts: { A股: '结构性分化', 港股: '流动性承压', 美股: '高估值承压', 人民币: '偏弱', 黄金: '震荡' },
    observations: [
      { country: 'CN', metric: '制造业PMI', value: 50.4, forecast: 50.1, previous: 49.8, unit: '指数', date: '2026-08-01', next_release_date: '2026-09-01', next_release_at: '2026-08-31 09:30' },
      { country: 'US', metric: '非农就业', value: 18, forecast: 15, previous: 16, unit: '万人', date: '2026-08-07', next_release_date: null },
    ],
    economic_data_impacts: [
      { country: 'CN', metric: '制造业PMI', direction: '正面', summary: '制造业重回扩张，对A股周期板块形成支撑。' },
      { country: 'US', metric: '非农就业', direction: '负面', summary: '就业偏强推迟降息预期，压制成长股估值。' },
    ],
    news: [{ title: '政策新闻', source: '央视新闻', time: '2026-08-15' }],
    source_health: [{ source: 'news_cctv', status: 'success' }],
  },
  macro_created_at: '2026-08-15T10:00:00+08:00',
  watchlist: [{
    code: '600000', name: '浦发银行', report_created_at: '2026-08-15T10:05:00+08:00',
    report: {
      headline: '公告影响偏中性', direction: '中性', strength: '弱', horizon: '1-3日',
      confidence: 68, today_summary: '今日新增一条公告。', rolling_7d_summary: '近七日信息平稳。',
      pricing_state: '部分定价', reasons: ['公告内容已确认'], risks: ['关注后续执行'],
      watch_conditions: ['观察成交量'], events: [{ title: '公司公告', source: '上交所', published_at: '2026-08-15' }],
    },
  }],
  latest_run: null,
};

describe('信息总览', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiFetch.mockImplementation(path => {
      if (path === '/api/intelligence/overview') return Promise.resolve(overview);
      return Promise.resolve([]);
    });
  });

  it('呈现宏观结论和中美跨市场传导链', async () => {
    render(<News />);
    expect(await screen.findByText('海外流动性偏紧，A股结构性分化')).toBeInTheDocument();
    expect(screen.getByText('美国非农偏强')).toBeInTheDocument();
    expect(screen.getByText(/推迟降息并抬升美债收益率/)).toBeInTheDocument();
  });

  it('将关键经济数据拆分为中国和美国并显示红绿影响', async () => {
    render(<News />);
    await screen.findByText('海外流动性偏紧，A股结构性分化');

    const china = screen.getByRole('region', { name: '中国关键经济数据' });
    const usa = screen.getByRole('region', { name: '美国关键经济数据' });
    expect(china).toHaveTextContent('制造业PMI');
    expect(china).toHaveTextContent('预期 50.1');
    expect(china).toHaveTextContent('前值 49.8');
    expect(china).toHaveTextContent('下次公布：2026-08-31 09:30');
    expect(china.querySelector('.macro-impact-positive')).toHaveTextContent('正面');
    expect(usa).toHaveTextContent('非农就业');
    expect(usa).toHaveTextContent('下次公布：待公布');
    expect(usa.querySelector('.macro-impact-negative')).toHaveTextContent('负面');
  });

  it('切换特别关注并打开个股详情', async () => {
    render(<News />);
    await screen.findByText('海外流动性偏紧，A股结构性分化');
    fireEvent.click(screen.getByRole('button', { name: /特别关注/ }));
    expect(screen.getByText('浦发银行')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /查看影响详情/ }));
    expect(screen.getByRole('dialog')).toHaveTextContent('近七日信息平稳');
  });

  it('开始更新后通过实时区域展示进度', async () => {
    apiRequest.mockResolvedValueOnce({ run_id: 'run-1', status: 'queued', progress: 0, stage: '等待开始' });
    apiRequest.mockResolvedValueOnce({ run_id: 'run-1', status: 'complete', progress: 100, stage: '信息情报已更新' });
    render(<News />);
    await screen.findByText('海外流动性偏紧，A股结构性分化');
    fireEvent.click(screen.getByRole('button', { name: '更新信息情报' }));
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('信息情报已更新'));
  });
});
