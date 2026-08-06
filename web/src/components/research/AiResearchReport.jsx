import React, { useState } from 'react';
import TradePlan from './TradePlan';
import ReportDetails from './ReportDetails';
import { formatPercent, horizonLabel, reportCanAdvise } from './reportFormat';
import './research.css';

const HORIZONS = ['short', 'medium', 'long'];

export default function AiResearchReport({ report }) {
  const [horizon, setHorizon] = useState('medium');
  if (!report) return null;

  const decision = report.horizons?.[horizon];
  if (!decision) return <div className="report-empty">研报周期数据不完整</div>;
  const canAdvise = reportCanAdvise(report.quality_gate, horizon) && report.status === 'valid';

  return (
    <section className="ai-report" aria-label="AI 综合研报">
      <header className="ai-report__header">
        <div>
          <span className="ai-report__eyebrow">AI 综合研究决策</span>
          <h2>{report.name} <code>{report.code}</code></h2>
        </div>
        <div className={`report-status report-status--${report.status}`}>
          {report.status === 'valid' ? '建议有效' : '建议暂停'}
        </div>
      </header>

      <div className="horizon-tabs" role="tablist" aria-label="分析周期">
        {HORIZONS.map(item => (
          <button
            key={item}
            type="button"
            role="tab"
            aria-selected={horizon === item}
            className={horizon === item ? 'is-active' : ''}
            onClick={() => setHorizon(item)}
          >
            {horizonLabel(item)}
          </button>
        ))}
      </div>

      {!canAdvise && (
        <div className="quality-warning" role="status">
          当前周期未通过严格质量门槛，页面不会展示可执行买卖建议。
        </div>
      )}

      <div className="advice-panel">
        <div>
          <span>一句话建议</span>
          <p>{decision.one_sentence_advice}</p>
        </div>
        <strong>{formatPercent((decision.confidence || 0) * 100)}<small>综合置信度</small></strong>
      </div>

      <section className="report-section">
        <div className="report-section__heading">
          <h3>具体买卖点及依据</h3>
          <span>价格区间 + 触发条件 + 分批仓位</span>
        </div>
        <TradePlan
          general={canAdvise ? decision.general_trade_plan : []}
          personalized={canAdvise ? decision.personalized_trade_plan : []}
        />
      </section>

      <div className="overview-grid">
        <article>
          <h3>公司基本面概览</h3>
          <p>{decision.fundamental_overview}</p>
        </article>
        <article>
          <h3>外部环境与新闻影响</h3>
          <p>{decision.external_news_impact}</p>
        </article>
      </div>

      <div className="report-meta">
        <span>质量评分 <b>{report.quality_gate?.score ?? '—'}</b></span>
        <span>行情截止 <b>{report.data_as_of}</b></span>
        <span>财务截止 <b>{report.financial_as_of}</b></span>
        <span>本周期有效至 <b>{new Date(report.expires_at?.[horizon]).toLocaleDateString('zh-CN')}</b></span>
      </div>

      <ReportDetails details={report.details} />
    </section>
  );
}
