import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import Portfolio from '../Portfolio';
import { apiFetch } from '../../api';


vi.mock('../../api', () => ({ apiFetch: vi.fn() }));
vi.mock('chart.js/auto', () => ({
  default: class MockChart {
    destroy() {}
  },
}));
vi.mock('chartjs-plugin-datalabels', () => ({ default: {} }));


describe('Portfolio', () => {
  beforeEach(() => {
    apiFetch.mockImplementation(async (path) => {
      if (path === '/api/portfolio') {
        return {
          positions: [],
          targets: [],
          summary: { total_value: 0, total_cost: 0, total_pnl: 0, total_pnl_pct: 0 },
        };
      }
      if (path === '/api/portfolio/tags') return {};
      if (path.startsWith('/api/portfolio/curve')) return [];
      return null;
    });
  });

  it('shows ETF as a first-class type and labels the curve as a current-position backtest', async () => {
    render(<Portfolio />);

    await waitFor(() => expect(screen.getByText('当前持仓')).toBeInTheDocument());
    expect(screen.getByRole('button', { name: 'ETF 0' })).toBeInTheDocument();
    expect(screen.getByText('持仓市值回溯（按当前份额，不代表历史收益率）')).toBeInTheDocument();
  });
});
