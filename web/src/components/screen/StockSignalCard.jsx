import React from 'react';
import './screen.css';

const RULE_CLASS = {
  B1: 'signal-chip--blue',
  红砖: 'signal-chip--red',
  B1宽松: 'signal-chip--blue',
  B2: 'signal-chip--amber',
  单针: 'signal-chip--rose',
};

function formatNumber(value, digits = 2) {
  const number = Number(value);
  return Number.isFinite(number) ? number.toFixed(digits) : '—';
}

function formatMarketCap(value) {
  const number = Number(value);
  if (!Number.isFinite(number) || number <= 0) return '';
  return `${(number / 100000000).toFixed(number >= 10000000000 ? 0 : 1)}亿`;
}

function Star({ active }) {
  return (
    <svg className={active ? 'signal-star signal-star--active' : 'signal-star'} viewBox="0 0 20 20" aria-hidden="true">
      <path d="m10 1.8 2.45 4.96 5.48.8-3.97 3.86.94 5.46L10 14.3l-4.9 2.58.94-5.46L2.07 7.56l5.48-.8L10 1.8Z" />
    </svg>
  );
}

export default function StockSignalCard({ stock, detail, rank, onOpen }) {
  const metrics = detail?.metrics || {};
  const score = Number(detail?.quality_score || 0);
  const passed = detail?.passed_dimensions;
  const change = Number.isFinite(Number(metrics.pct_change))
    ? Number(metrics.pct_change)
    : Number(stock.pct_chg || 0);
  const marketCap = formatMarketCap(stock.total_mv);
  const stars = Math.max(0, Math.min(5, Math.ceil(score / 20)));

  return (
    <button
      type="button"
      className="signal-card"
      aria-label={`查看${stock.name || stock.code}详情`}
      onClick={onOpen}
    >
      <span className={`signal-card__accent signal-card__accent--${detail?.status === '重点关注' ? 'focus' : detail?.status === '候选' ? 'candidate' : 'watch'}`} />

      <span className="signal-card__header">
        <span className="signal-card__identity">
          <span className={`signal-rank ${rank <= 3 ? 'signal-rank--top' : ''}`}>{rank}</span>
          <span>
            <span className="signal-card__name">{stock.name || stock.code}</span>
            <span className="signal-card__meta">
              {stock.code}{marketCap ? ` · ${marketCap}` : ''}
            </span>
          </span>
        </span>
        <span className={`signal-status signal-status--${detail?.status === '重点关注' ? 'focus' : detail?.status === '候选' ? 'candidate' : 'watch'}`}>
          {detail?.status || '指标加载中'}
        </span>
      </span>

      <span className="signal-card__chips">
        {stock.rules.map(rule => (
          <span key={rule} className={`signal-chip ${RULE_CLASS[rule] || ''}`}>
            {rule}<span>{stock.details?.[rule]}</span>
          </span>
        ))}
        {detail && (
          <>
            <span className={`signal-chip ${metrics.dual_bull ? 'signal-chip--green' : 'signal-chip--red'}`}>
              {metrics.dual_bull ? '双线多头' : '双线空头'}
            </span>
            <span className="signal-chip signal-chip--blue">{passed}/12</span>
            <span className="signal-chip signal-chip--green">J={formatNumber(metrics.j, 1)}</span>
            <span className={metrics.brick_red ? 'signal-chip signal-chip--red' : 'signal-chip'}>{metrics.brick_label}</span>
          </>
        )}
        {stock.industry && <span className="signal-chip signal-chip--muted">{stock.industry}</span>}
      </span>

      <span className={detail ? 'signal-card__summary' : 'signal-card__summary signal-card__summary--loading'}>
        {detail?.summary || '正在计算黄白线、KDJ 与 12 维度信号…'}
      </span>

      <span className="signal-card__metrics">
        <span><small>收盘</small><strong>{formatNumber(metrics.close ?? stock.close)}</strong></span>
        <span><small>涨跌</small><strong className={change >= 0 ? 'metric-up' : 'metric-down'}>{change >= 0 ? '+' : ''}{formatNumber(change)}%</strong></span>
        <span><small>距黄线</small><strong>{detail ? `${Number(metrics.distance_yellow_pct) >= 0 ? '+' : ''}${formatNumber(metrics.distance_yellow_pct)}%` : '—'}</strong></span>
        <span><small>综合质量</small><strong className="metric-score">{detail ? score : '—'}</strong></span>
      </span>

      <span className="signal-card__footer">
        <span className="signal-stars" aria-label={`${stars} 星`}>
          {[0, 1, 2, 3, 4].map(index => <Star key={index} active={index < stars} />)}
        </span>
        <span>换手 {formatNumber(metrics.turnover ?? stock.turnover)}% · {stock.date}</span>
      </span>
    </button>
  );
}
