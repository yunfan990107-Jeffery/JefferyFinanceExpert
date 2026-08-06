import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it } from 'vitest';
import AiResearchReport from '../AiResearchReport';

const action = {
  action: 'initial_buy',
  price_range: { low: 98, high: 102 },
  triggers: ['缩量企稳'],
  position_delta_pct: 10,
  reasons: [{ kind: 'technical', summary: '黄线支撑', source: 'daily_k', as_of: '2026-08-04' }],
  invalidation_conditions: [{ kind: 'price_below', description: '跌破 94', threshold: 94 }],
  confidence: 0.76,
  horizon: 'medium',
  scope: 'general',
};

const decision = {
  horizon: 'medium',
  one_sentence_advice: '等待回踩后分批买入。',
  confidence: 0.76,
  general_trade_plan: [action],
  personalized_trade_plan: [{ ...action, scope: 'personalized', position_delta_pct: 5 }],
  fundamental_overview: '公司基本面概览正文',
  external_news_impact: '外部环境与新闻影响正文',
  key_reasons: action.reasons,
  main_risks: ['需求风险'],
  invalidation_conditions: action.invalidation_conditions,
};

const sampleReport = {
  report_id: 'R1', code: '600000', name: '示例股份',
  generated_at: '2026-08-05T22:30:00+08:00', data_as_of: '2026-08-04', financial_as_of: '2026-06-30', snapshot_hash: 'snapshot-v1', status: 'valid',
  quality_gate: { passed: true, score: 100, missing_items: [], stale_items: [], conflicts: [], blocked_horizons: [] },
  z_ge_signals: [],
  horizons: { short: { ...decision, horizon: 'short' }, medium: decision, long: { ...decision, horizon: 'long' } },
  details: {
    technical: '技术面详细分析', fundamental: '基本面详细分析', industry_macro: '行业宏观详细分析',
    news_events: '新闻面详细分析', devil_advocate: '反方观点', risk_review: '风险审查',
  },
  sources: [],
  expires_at: { short: '2026-08-06T22:30:00+08:00', medium: '2026-08-12T22:30:00+08:00', long: '2026-09-04T22:30:00+08:00' },
};

it('shows the required key report content', () => {
  render(<AiResearchReport report={sampleReport} />);
  expect(screen.getByText('一句话建议')).toBeInTheDocument();
  expect(screen.getByText('具体买卖点及依据')).toBeInTheDocument();
  expect(screen.getByText('公司基本面概览')).toBeInTheDocument();
  expect(screen.getByText('外部环境与新闻影响')).toBeInTheDocument();
});

it('reveals detailed reports on demand', async () => {
  render(<AiResearchReport report={sampleReport} />);
  expect(screen.queryByText('技术面详细分析')).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole('button', { name: '查看详细研报' }));
  expect(screen.getByText('技术面详细分析')).toBeVisible();
});
