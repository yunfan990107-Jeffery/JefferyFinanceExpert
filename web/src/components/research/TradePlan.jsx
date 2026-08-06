import React from 'react';
import { actionLabel, formatPercent, formatPrice } from './reportFormat';

function ActionCard({ action }) {
  const isBuy = action.position_delta_pct > 0;
  return (
    <article className={`trade-action ${isBuy ? 'trade-action--buy' : 'trade-action--sell'}`}>
      <div className="trade-action__topline">
        <span className="trade-action__label">{actionLabel(action.action)}</span>
        <strong>{formatPrice(action.price_range?.low)}–{formatPrice(action.price_range?.high)}</strong>
        <span className="trade-action__position">
          {isBuy ? '+' : ''}{formatPercent(action.position_delta_pct)} 仓位
        </span>
      </div>
      <div className="trade-action__body">
        <div>
          <h5>触发条件</h5>
          <ul>{action.triggers?.map(trigger => <li key={trigger}>{trigger}</li>)}</ul>
        </div>
        <div>
          <h5>支撑理由</h5>
          <ul>{action.reasons?.map((reason, index) => (
            <li key={`${reason.source}-${index}`}>
              {reason.summary}<small>{reason.source} · {reason.as_of}</small>
            </li>
          ))}</ul>
        </div>
      </div>
      <div className="trade-action__footer">
        <span>失效：{action.invalidation_conditions?.map(rule => rule.description).join('；')}</span>
        <span>置信度 {formatPercent((action.confidence || 0) * 100)}</span>
      </div>
    </article>
  );
}

export default function TradePlan({ general = [], personalized = [] }) {
  if (!general.length && !personalized.length) {
    return <div className="report-empty">当前周期未达到严格建议门槛，暂不提供买卖点。</div>;
  }
  return (
    <div className="trade-plan">
      <div>
        <h4>通用策略</h4>
        {general.length ? general.map((action, index) => (
          <ActionCard key={`general-${action.action}-${index}`} action={action} />
        )) : <p className="report-muted">暂无通用动作</p>}
      </div>
      <div>
        <h4>结合当前持仓</h4>
        {personalized.length ? personalized.map((action, index) => (
          <ActionCard key={`personal-${action.action}-${index}`} action={action} />
        )) : <p className="report-muted">暂无个人化动作</p>}
      </div>
    </div>
  );
}
