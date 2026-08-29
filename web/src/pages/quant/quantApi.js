import { apiRequest } from '../../api';

export const getQuantDataStatus = () => apiRequest('/api/quant/data/status');

export const submitQuantBacktest = payload => apiRequest('/api/quant/backtests', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(payload),
});

export const getQuantBacktestStatus = runId => apiRequest(`/api/quant/backtests/${runId}`);

export const getQuantBacktestReport = runId => apiRequest(`/api/quant/backtests/${runId}/report`);
