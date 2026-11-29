import React, { useEffect, useMemo, useState } from 'react';
import QuantLineChart from '../../components/quant/QuantLineChart';
import QuantMetric from '../../components/quant/QuantMetric';
import QuantPageHeader from '../../components/quant/QuantPageHeader';
import QuantStrategyBuilder from '../../components/quant/QuantStrategyBuilder';
import { getQuantBacktestReport, getQuantBacktestStatus, submitQuantBacktest } from './quantApi';
import { buildStrategyDraft, PREVIEW_EQUITY, QUANT_STRATEGIES } from './quantData';
import './quant.css';

const RUNNING = new Set(['queued', 'running']);

function percent(value) {
  if (value == null || !Number.isFinite(Number(value))) return '—';
  return `${Number(value) >= 0 ? '+' : ''}${(Number(value) * 100).toFixed(2)}%`;
}

function number(value, digits = 2) {
  if (value == null || !Number.isFinite(Number(value))) return '—';
  return Number(value).toFixed(digits);
}

function drawdownPercent(value) {
  if (value == null || !Number.isFinite(Number(value))) return '—';
  return `-${Math.abs(Number(value) * 100).toFixed(2)}%`;
}

export default function LegacyQuantBacktest() {
  const [form, setForm] = useState({ strategy: QUANT_STRATEGIES[0].path, start: '2021-01-01', end: '2025-12-31' });
  const [draft, setDraft] = useState(() => buildStrategyDraft(QUANT_STRATEGIES[0].id));
  const [draftDirty, setDraftDirty] = useState(false);
  const [showAiDraftGuide, setShowAiDraftGuide] = useState(false);
  const [run, setRun] = useState(null);
  const [report, setReport] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!run?.run_id || !RUNNING.has(run.status)) return undefined;
    let stopped = false;
    const poll = async () => {
      try {
        const status = await getQuantBacktestStatus(run.run_id);
        if (stopped) return;
        setRun(status);
        if (status.status === 'done') setReport(await getQuantBacktestReport(run.run_id));
        if (status.status === 'failed') setError(status.error || '回测任务失败');
      } catch (pollError) {
        if (!stopped) setError(pollError.message);
      }
    };
    const timer = window.setInterval(poll, 1200);
    poll();
    return () => { stopped = true; window.clearInterval(timer); };
  }, [run?.run_id, run?.status]);

  const submit = async event => {
    event.preventDefault();
    setError('');
    setReport(null);
    try {
      const result = await submitQuantBacktest({ strategy_path: form.strategy, start: form.start, end: form.end });
      setRun({ run_id: result.run_id, status: 'queued' });
    } catch (submitError) {
      setRun(null);
      setError(submitError.message);
    }
  };

  const selectStrategy = path => {
    const strategy = QUANT_STRATEGIES.find(item => item.path === path) || QUANT_STRATEGIES[0];
    setForm(current => ({ ...current, strategy: path }));
    setDraft(buildStrategyDraft(strategy.id));
    setDraftDirty(false);
    setError('');
  };

  const selectedStrategy = QUANT_STRATEGIES.find(item => item.path === form.strategy) || QUANT_STRATEGIES[0];
  const resetDraft = () => {
    setDraft(buildStrategyDraft(selectedStrategy.id));
    setDraftDirty(false);
  };

  const metrics = report?.metrics || {};
  const equityValues = useMemo(() => report?.equity_curve?.map(item => Number(item.nav ?? item.equity)).filter(Number.isFinite) || [], [report]);
  const chartSeries = report ? [{ name: '策略净值', color: '#2563eb', values: equityValues }] : [
    { name: '策略示例', color: '#2563eb', values: PREVIEW_EQUITY.strategy },
    { name: '基准示例', color: '#94a3b8', values: PREVIEW_EQUITY.benchmark },
  ];

  return (
    <div className="quant-page">
      <QuantPageHeader eyebrow="BACKTEST LAB" title="策略回测研究" description="固定数据快照、策略版本和成交假设，验证策略是否值得进入选股环节。" />

      <div className="quant-workbench-grid">
        <aside className="quant-config-panel card">
          <div className="quant-section-heading"><div><span>EXPERIMENT SETUP</span><h3>回测配置</h3></div><button className="quant-ai-draft-button" type="button" onClick={() => setShowAiDraftGuide(value => !value)}>＋ 与 AI 共建</button></div>
          {showAiDraftGuide && <div className="quant-ai-draft-guide"><strong>AI 负责生成可审核的大策略草案</strong><p>你描述交易逻辑后，AI 将其整理为买入条件、卖出条件、风险兜底和开放参数；确认后再发布为新版本。当前先保留这个入口，避免未审核草案直接执行。</p></div>}
          <form onSubmit={submit} className="quant-form">
            <label><span>发布策略模板</span><select value={form.strategy} onChange={event => selectStrategy(event.target.value)}>{QUANT_STRATEGIES.map(item => <option key={item.id} value={item.path}>{item.name}</option>)}</select><small className="quant-field-help">大策略由你与 AI 共建、审核并形成固定版本</small></label>
            <QuantStrategyBuilder
              draft={draft}
              dirty={draftDirty}
              onChange={value => { setDraft(value); setDraftDirty(true); }}
              onReset={resetDraft}
            />
            <div className="quant-form-row">
              <label><span>开始日期</span><input type="date" value={form.start} onChange={event => setForm(current => ({ ...current, start: event.target.value }))} /></label>
              <label><span>结束日期</span><input type="date" value={form.end} onChange={event => setForm(current => ({ ...current, end: event.target.value }))} /></label>
            </div>
            <div className="quant-assumption-box">
              <div><span>初始资金</span><strong>¥1,000,000</strong></div>
              <div><span>成交时点</span><strong>次日开盘</strong></div>
              <div><span>持仓上限</span><strong>10 只</strong></div>
              <div><span>费用模型</span><strong>标准 A 股</strong></div>
            </div>
            {draftDirty && <div className="quant-draft-warning"><strong>参数草案尚未发布</strong><span>当前后端只能运行已发布策略。参数化草案 API 接入前，不会用错误参数启动回测。</span></div>}
            <button className="quant-primary-button" type="submit" disabled={RUNNING.has(run?.status) || draftDirty}>{RUNNING.has(run?.status) ? '回测运行中…' : draftDirty ? '草案待发布' : '运行已发布策略'}</button>
          </form>
          {run && <div className={`quant-run-status is-${run.status}`}><i /><div><strong>{run.status === 'done' ? '回测完成' : run.status === 'failed' ? '回测失败' : run.status === 'running' ? '正在计算' : '等待执行'}</strong><code>{run.run_id}</code></div></div>}
          {error && <p className="quant-inline-error">{error}</p>}
        </aside>

        <main className="quant-results-panel">
          {!report && <div className="quant-preview-notice"><span>界面预览</span>下方曲线和指标用于确认页面结构，运行真实回测后会自动替换。</div>}
          <section className="quant-metric-grid">
            <QuantMetric label="总收益" value={report ? percent(metrics.total_return) : '+38.20%'} detail={report ? '成本后策略收益' : '预览值'} tone="primary" />
            <QuantMetric label="最大回撤" value={report ? drawdownPercent(metrics.max_drawdown) : '-9.40%'} detail="峰值至谷值" tone="negative" />
            <QuantMetric label="胜率" value={report ? percent(metrics.win_rate) : '61.20%'} detail={`交易 ${report ? metrics.trade_count ?? report.trades?.length ?? 0 : 42} 次`} />
            <QuantMetric label="盈亏比" value={report ? number(metrics.profit_factor) : '1.68'} detail="Profit Factor" tone="positive" />
          </section>
          <section className="quant-card card">
            <div className="quant-section-heading"><div><span>CAPITAL PERFORMANCE</span><h3>策略净值与基准</h3></div><small>{report ? `${report.sample_start} — ${report.sample_end}` : '示例区间'}</small></div>
            <QuantLineChart series={chartSeries} />
          </section>
          <div className="quant-two-column">
            <section className="quant-card card">
              <div className="quant-section-heading"><div><span>RISK CHECK</span><h3>风险与执行质量</h3></div></div>
              <div className="quant-risk-list">
                <div><span>年化收益</span><strong>{report ? percent(metrics.annualized_return) : '+16.8%'}</strong></div>
                <div><span>Sharpe</span><strong>{report ? number(metrics.sharpe) : '1.21'}</strong></div>
                <div><span>Calmar</span><strong>{report ? number(metrics.calmar) : '1.79'}</strong></div>
                <div><span>拒单数量</span><strong>{report ? Object.values(report.reject_reasons || {}).reduce((sum, value) => sum + Number(value || 0), 0) : '3'}</strong></div>
              </div>
            </section>
            <section className="quant-card card">
              <div className="quant-section-heading"><div><span>RESEARCH LIMITS</span><h3>结果边界</h3></div></div>
              <ul className="quant-limit-list">
                <li>当前股票池存在幸存者偏差</li>
                <li>历史 ST 状态来自名称区间近似</li>
                <li>收盘信号按下一交易日开盘保守成交</li>
                <li>回测表现不代表未来收益</li>
              </ul>
            </section>
          </div>
        </main>
      </div>
    </div>
  );
}
