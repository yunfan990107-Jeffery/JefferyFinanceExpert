import React, { useMemo, useState } from 'react';
import QuantLineChart from '../../components/quant/QuantLineChart';
import QuantPageHeader from '../../components/quant/QuantPageHeader';
import { PREVIEW_COMPARISON, PREVIEW_EQUITY, QUANT_STRATEGIES } from './quantData';
import './quant.css';

const COLORS = ['#2563eb', '#7c3aed', '#0f9f76', '#e58a16'];

export default function QuantStockCompare() {
  const [code, setCode] = useState('600519.SH');
  const [selected, setSelected] = useState(() => new Set(QUANT_STRATEGIES.map(item => item.id)));
  const [hasPreview, setHasPreview] = useState(false);

  const comparison = PREVIEW_COMPARISON.filter(item => selected.has(item.id));
  const chartSeries = useMemo(() => comparison.map((item, index) => ({
    name: item.name,
    color: COLORS[index % COLORS.length],
    values: PREVIEW_EQUITY.strategy.map((value, point) => 100 + (value - 100) * (0.55 + item.return / 70) + Math.sin(point * (index + 1)) * 1.5),
  })), [comparison]);
  const best = [...comparison].sort((a, b) => b.stability - a.stability)[0];

  const toggleStrategy = id => setSelected(current => {
    const next = new Set(current);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });

  return (
    <div className="quant-page">
      <QuantPageHeader eyebrow="SINGLE STOCK LAB" title="单股多策略对比" description="研究一只股票的历史股性，比较不同操作模式的样本外收益、回撤和稳定程度。" />
      <div className="quant-preview-notice"><span>界面框架</span>当前展示为交互预览；真实单股寻优结果将在数据和首轮回测通过后接入。</div>

      <section className="quant-stock-query card">
        <div className="quant-stock-query-main"><label htmlFor="quant-stock-code">股票代码</label><input id="quant-stock-code" value={code} onChange={event => setCode(event.target.value.toUpperCase())} placeholder="例如 600519.SH" /></div>
        <div className="quant-date-range"><label><span>开始日期</span><input type="date" defaultValue="2018-01-01" /></label><label><span>结束日期</span><input type="date" defaultValue="2025-12-31" /></label></div>
        <button className="quant-primary-button" type="button" disabled={!selected.size || !code.trim()} onClick={() => setHasPreview(true)}>加载对比示例</button>
      </section>

      <section className="quant-strategy-toggle-row">
        {QUANT_STRATEGIES.map((strategy, index) => <button type="button" key={strategy.id} className={selected.has(strategy.id) ? 'is-active' : ''} onClick={() => toggleStrategy(strategy.id)}><i style={{ background: COLORS[index] }} />{strategy.short}<span>{selected.has(strategy.id) ? '已选' : '未选'}</span></button>)}
      </section>

      {!hasPreview ? (
        <div className="quant-empty-state card"><div className="quant-empty-icon">⌁</div><h3>选择股票并开始比较</h3><p>系统不会只按历史胜率推荐策略，还会检查样本量、样本外表现和参数稳定性。</p></div>
      ) : (
        <>
          <section className="quant-card card">
            <div className="quant-section-heading"><div><span>OUT-OF-SAMPLE COMPARISON</span><h3>{code} · 策略净值对比</h3></div><span className="quant-sample-badge">示例数据</span></div>
            <QuantLineChart series={chartSeries} />
          </section>

          <section className="quant-card card">
            <div className="quant-section-heading"><div><span>ROBUSTNESS TABLE</span><h3>策略表现</h3></div><small>稳定性优先，不以单一胜率排序</small></div>
            <div className="quant-stock-table-wrap"><table className="quant-stock-table quant-compare-table"><thead><tr><th>策略</th><th>样本外收益</th><th>最大回撤</th><th>胜率</th><th>盈亏比</th><th>交易次数</th><th>稳定性</th><th>结论</th></tr></thead><tbody>
              {comparison.map(item => <tr key={item.id}><td><strong>{item.name}</strong><small>{item.id}</small></td><td className="is-up">+{item.return.toFixed(1)}%</td><td className="is-down">{item.drawdown.toFixed(1)}%</td><td>{item.winRate.toFixed(1)}%</td><td>{item.profitFactor.toFixed(2)}</td><td>{item.trades}</td><td><div className="quant-stability"><i style={{ width: `${item.stability}%` }} /><span>{item.stability}</span></div></td><td><span className={item.id === best?.id ? 'quant-best-badge' : 'quant-neutral-badge'}>{item.id === best?.id ? '稳健候选' : '继续观察'}</span></td></tr>)}
            </tbody></table></div>
          </section>

          {best && <section className="quant-evidence-card"><div><span>当前证据</span><h3>{best.name}的跨窗口稳定性相对更好</h3><p>这是页面布局示例。真实系统只有在交易次数和样本外窗口满足门槛时，才会输出“稳健候选”；否则显示“证据不足”。</p></div><dl><div><dt>稳定性</dt><dd>{best.stability}/100</dd></div><div><dt>样本交易</dt><dd>{best.trades} 次</dd></div><div><dt>最大回撤</dt><dd>{best.drawdown.toFixed(1)}%</dd></div></dl></section>}
        </>
      )}
    </div>
  );
}
