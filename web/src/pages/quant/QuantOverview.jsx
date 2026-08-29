import React, { useEffect, useState } from 'react';
import QuantPageHeader from '../../components/quant/QuantPageHeader';
import QuantMetric from '../../components/quant/QuantMetric';
import { getQuantDataStatus } from './quantApi';
import { QUANT_STRATEGIES } from './quantData';
import './quant.css';

const CAPABILITIES = [
  { id: 'quant-backtest', index: '01', title: '策略回测研究', text: '配置策略、样本区间与成交成本，验证收益、回撤和交易执行。', action: '进入回测' },
  { id: 'quant-screen', index: '02', title: '策略选股', text: '用已经验证的规则扫描当前主板股票，保留信号构成和数据版本。', action: '进入选股' },
  { id: 'quant-stock', index: '03', title: '单股策略对比', text: '比较同一股票在多种策略下的样本外表现、风险与参数稳定性。', action: '开始对比' },
];

export default function QuantOverview({ onNavigate }) {
  const [dataStatus, setDataStatus] = useState(null);
  const [statusError, setStatusError] = useState('');

  useEffect(() => {
    let active = true;
    getQuantDataStatus()
      .then(data => active && setDataStatus(data))
      .catch(error => active && setStatusError(error.message));
    return () => { active = false; };
  }, []);

  const dataVersion = dataStatus?.data_version;
  const readiness = statusError ? '连接异常' : dataVersion ? '数据可用' : '读取中';

  return (
    <div className="quant-page">
      <QuantPageHeader
        eyebrow="QUANT RESEARCH WORKSPACE"
        title="量化交易系统"
        description="从策略验证、当日选股到单股适配，建立可复现的个人量化研究闭环。"
        actions={<span className={`quant-status-pill ${statusError ? 'is-danger' : dataVersion ? 'is-ready' : ''}`}><i />{readiness}</span>}
      />

      <section className="quant-hero-grid">
        <div className="quant-hero card">
          <div className="quant-hero-copy">
            <span className="quant-kicker">研究主线</span>
            <h3>先验证策略，再寻找机会</h3>
            <p>所有信号都绑定数据版本、策略参数与执行假设。AI 可以解释结果，但不会替代确定性回测和风险门槛。</p>
          </div>
          <div className="quant-flow" aria-label="量化研究流程">
            <span>回测验证</span><b>→</b><span>策略入库</span><b>→</b><span>当日选股</span><b>→</b><span>单股复核</span>
          </div>
        </div>
        <div className="quant-system-card card">
          <div className="quant-section-heading"><div><span>系统状态</span><h3>研究环境</h3></div><span className="quant-live-dot">LOCAL</span></div>
          <dl className="quant-status-list">
            <div><dt>数据版本</dt><dd>{dataVersion || '等待数据仓库'}</dd></div>
            <div><dt>核心策略</dt><dd>{QUANT_STRATEGIES.length} 个</dd></div>
            <div><dt>成交模型</dt><dd>T+1 · 次日开盘</dd></div>
            <div><dt>股票范围</dt><dd>当前主板非 ST</dd></div>
          </dl>
          {statusError && <p className="quant-inline-error">数据状态接口暂不可用：{statusError}</p>}
        </div>
      </section>

      <section className="quant-metric-grid quant-overview-metrics">
        <QuantMetric label="数据口径" value="日频" detail="原始价成交 · 连续价研究" />
        <QuantMetric label="信号执行" value="T + 1" detail="收盘信号，下一交易日执行" tone="primary" />
        <QuantMetric label="策略版本" value="4" detail="B1 / 砖型图 / 双上五 / 组合" />
        <QuantMetric label="风险约束" value="已启用" detail="停牌、涨跌停、费用、滑点" tone="positive" />
      </section>

      <section className="quant-capability-grid">
        {CAPABILITIES.map(item => (
          <article className="quant-capability-card card" key={item.id}>
            <span className="quant-capability-index">{item.index}</span>
            <h3>{item.title}</h3>
            <p>{item.text}</p>
            <button type="button" onClick={() => onNavigate(item.id)}>{item.action}<span>→</span></button>
          </article>
        ))}
      </section>

      <section className="quant-card card">
        <div className="quant-section-heading">
          <div><span>STRATEGY REGISTRY</span><h3>当前策略</h3></div>
          <small>策略名称、参数和版本在三个研究页面保持一致</small>
        </div>
        <div className="quant-strategy-list">
          {QUANT_STRATEGIES.map((strategy, index) => (
            <div key={strategy.id}>
              <span className="quant-strategy-mark">{String(index + 1).padStart(2, '0')}</span>
              <div><strong>{strategy.name}</strong><small>{strategy.description}</small></div>
              <code>{strategy.id}</code>
              <span className="quant-version">v1</span>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
