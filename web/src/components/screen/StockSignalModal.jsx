import React, { useEffect, useRef, useState } from 'react';
import KlineChart from '../KlineChart';
import BrickChart from '../research/BrickChart';
import WatchToggleButton from '../WatchToggleButton';
import './screen.css';

const SIGNAL_MA_PERIODS = [5, 20, 60];

function formatValue(value, digits = 2) {
  const number = Number(value);
  return Number.isFinite(number) ? number.toFixed(digits) : '—';
}

function formatMarketCap(value) {
  const number = Number(value);
  return Number.isFinite(number) && number > 0 ? `${(number / 100000000).toFixed(0)} 亿` : '暂无市值数据';
}

function SectionTitle({ children }) {
  return (
    <h3 className="signal-modal__section-title">
      <span className="signal-modal__section-mark" aria-hidden="true" />
      {children}
    </h3>
  );
}

function MetricTable({ rows = [] }) {
  return (
    <div className="signal-table-wrap">
      <table className="signal-table">
        <thead><tr><th>指标</th><th>数值</th><th>判断</th></tr></thead>
        <tbody>
          {rows.map(row => (
            <tr key={row.key}>
              <td>{row.label}</td>
              <td className="signal-table__value">{row.value}</td>
              <td><span className={`signal-judgment signal-judgment--${row.tone}`}>{row.judgment}</span></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function StockSignalModal({ stock, detail, klineData, zgData, loading, error, onClose }) {
  const [mainLineMode, setMainLineMode] = useState('zg');
  const [subIndicator, setSubIndicator] = useState('kdj');
  const [visibleRange, setVisibleRange] = useState(null);
  const closeRef = useRef(null);

  useEffect(() => {
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    closeRef.current?.focus();
    const onKeyDown = event => {
      if (event.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.body.style.overflow = previousOverflow;
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [onClose]);

  const metrics = detail?.metrics || {};
  const keyLevels = [
    ['当前收盘', metrics.close],
    ['白线', metrics.white_line],
    ['黄线', metrics.yellow_line],
    ['60 日低点', metrics.low_60d],
  ];

  return (
    <div className="signal-modal-overlay" onMouseDown={event => event.target === event.currentTarget && onClose()}>
      <section className="signal-modal" role="dialog" aria-modal="true" aria-label={`${stock.name || stock.code}技术详情`}>
        <header className="signal-modal__header">
          <div>
            <div className="signal-modal__title-row">
              <h2>{stock.name || stock.code}</h2>
              <span className="signal-modal__code">{stock.code}</span>
              <span className={`signal-status signal-status--${detail?.status === '重点关注' ? 'focus' : detail?.status === '候选' ? 'candidate' : 'watch'}`}>
                {detail?.status || '加载中'}
              </span>
            </div>
            <p>{stock.industry || '行业未分类'} · {formatMarketCap(stock.total_mv)} · 数据截至 {stock.date || '—'}</p>
          </div>
          <WatchToggleButton code={stock.code} name={stock.name} />
          <button ref={closeRef} type="button" className="signal-modal__close" aria-label="关闭详情" onClick={onClose}>
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18" /></svg>
          </button>
        </header>

        <div className="signal-modal__body">
          {loading && <div className="signal-modal__loading" aria-live="polite">正在加载完整技术详情…</div>}
          {error && <div className="signal-modal__error" role="alert">{error}</div>}
          {!loading && detail && (
            <>
              <SectionTitle>关键价位</SectionTitle>
              <div className="signal-key-levels">
                {keyLevels.map(([label, value]) => (
                  <div key={label}><span>{label}</span><strong>{formatValue(value)}</strong></div>
                ))}
              </div>

              <SectionTitle>120 日 K 线 · 均线切换 · KDJ / MACD · 砖型图</SectionTitle>
              <div className="signal-chart-panel">
                <div className="signal-chart-controls">
                  <div className="signal-chart-controls__group" role="group" aria-label="主图均线">
                    <span>主图</span>
                    <button
                      type="button"
                      className={mainLineMode === 'zg' ? 'is-active' : ''}
                      onClick={() => setMainLineMode('zg')}
                    >
                      黄白线
                    </button>
                    <button
                      type="button"
                      className={mainLineMode === 'ma' ? 'is-active' : ''}
                      onClick={() => setMainLineMode('ma')}
                    >
                      MA5/20/60
                    </button>
                  </div>
                  <div className="signal-chart-controls__group" role="group" aria-label="副图指标">
                    <span>副图</span>
                    {['kdj', 'macd'].map(indicator => (
                      <button
                        key={indicator}
                        type="button"
                        className={subIndicator === indicator ? 'is-active' : ''}
                        onClick={() => setSubIndicator(indicator)}
                      >
                        {indicator.toUpperCase()}
                      </button>
                    ))}
                  </div>
                </div>
                {klineData?.length ? (
                  <KlineChart
                    data={klineData}
                    height={520}
                    subIndicator={subIndicator}
                    maMode={mainLineMode}
                    maPeriods={SIGNAL_MA_PERIODS}
                    zgSeries={zgData?.chart}
                    onVisibleRangeChange={setVisibleRange}
                  />
                ) : (
                  <div className="signal-chart-empty">K 线数据暂不可用</div>
                )}
                {zgData?.chart?.brick?.length > 0 && (
                  <div className="signal-brick-panel">
                    <BrickChart data={zgData.chart.brick} height={110} visibleRange={visibleRange} />
                  </div>
                )}
              </div>

              <SectionTitle>信号质量</SectionTitle>
              <MetricTable rows={detail.signal_quality} />

              <SectionTitle>位置判断</SectionTitle>
              <MetricTable rows={detail.position} />

              <SectionTitle>12 维度逐条明细</SectionTitle>
              <div className="signal-dimensions">
                {detail.dimensions.map((item, index) => (
                  <div key={item.key} className={item.passed ? 'signal-dimension signal-dimension--pass' : 'signal-dimension signal-dimension--fail'}>
                    <svg viewBox="0 0 20 20" aria-hidden="true">
                      {item.passed
                        ? <path d="m4 10 3.5 3.5L16 5.8" />
                        : <path d="m5.5 5.5 9 9m0-9-9 9" />}
                    </svg>
                    <span>{index + 1}. {item.label.replace(/^\d+\.\s*/, '')}</span>
                    <small>{item.value}</small>
                  </div>
                ))}
              </div>

              {stock.concepts && (
                <div className="signal-modal__note">
                  <strong>关联概念</strong>
                  <span>{stock.concepts.split('|').slice(0, 8).join(' · ')}</span>
                </div>
              )}
              <p className="signal-modal__disclaimer">关键价位和指标判断仅呈现量化事实，不构成买卖建议；明确交易建议请以 AI 综合研报为准。</p>
            </>
          )}
        </div>
      </section>
    </div>
  );
}
