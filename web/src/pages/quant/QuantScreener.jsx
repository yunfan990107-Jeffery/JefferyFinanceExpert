import React, { useMemo, useState } from 'react';
import QuantPageHeader from '../../components/quant/QuantPageHeader';
import { PREVIEW_STOCKS, QUANT_STRATEGIES } from './quantData';
import './quant.css';

export default function QuantScreener() {
  const [strategy, setStrategy] = useState(QUANT_STRATEGIES[0].id);
  const [minimumScore, setMinimumScore] = useState(65);
  const [query, setQuery] = useState('');
  const [hasPreview, setHasPreview] = useState(false);

  const rows = useMemo(() => PREVIEW_STOCKS.filter(stock => stock.score >= minimumScore && `${stock.name}${stock.code}`.toLowerCase().includes(query.toLowerCase())), [minimumScore, query]);

  return (
    <div className="quant-page">
      <QuantPageHeader eyebrow="STRATEGY SCREENER" title="量化策略选股" description="使用已经验证的策略扫描当前主板非 ST 股票，查看信号构成而不是只看一个总分。" />
      <div className="quant-preview-notice"><span>界面框架</span>选股结果 API 将在首轮回测验证后接入；点击运行只加载明确标注的布局示例。</div>

      <section className="quant-screen-controls card">
        <label><span>策略</span><select value={strategy} onChange={event => setStrategy(event.target.value)}>{QUANT_STRATEGIES.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
        <label><span>信号日期</span><input type="date" defaultValue="2026-08-27" /></label>
        <label><span>最低综合分</span><input type="number" min="0" max="100" value={minimumScore} onChange={event => setMinimumScore(Number(event.target.value))} /></label>
        <label><span>股票搜索</span><input value={query} onChange={event => setQuery(event.target.value)} placeholder="代码 / 名称" /></label>
        <button className="quant-primary-button" type="button" onClick={() => setHasPreview(true)}>加载界面示例</button>
      </section>

      {!hasPreview ? (
        <div className="quant-empty-state card"><div className="quant-empty-icon">⌁</div><h3>等待运行策略选股</h3><p>完成首轮真实回测后，这里将展示当日信号、因子得分和风险状态。</p></div>
      ) : (
        <section className="quant-card card">
          <div className="quant-section-heading">
            <div><span>PREVIEW RESULTS</span><h3>候选股票</h3></div>
            <div className="quant-result-meta"><span>示例数据</span><strong>{rows.length} 只</strong></div>
          </div>
          <div className="quant-stock-table-wrap">
            <table className="quant-stock-table">
              <thead><tr><th>排名 / 股票</th><th>综合分</th><th>B1</th><th>砖型图</th><th>双上五</th><th>当日涨跌</th><th>主要信号</th><th>风险</th></tr></thead>
              <tbody>{rows.map((stock, index) => (
                <tr key={stock.code}>
                  <td><div className="quant-stock-name"><span>{String(index + 1).padStart(2, '0')}</span><div><strong>{stock.name}</strong><small>{stock.code}</small></div></div></td>
                  <td><strong className="quant-score">{stock.score}</strong></td>
                  <td><div className="quant-mini-score"><i style={{ width: `${stock.b1}%` }} /><span>{stock.b1}</span></div></td>
                  <td><div className="quant-mini-score"><i style={{ width: `${stock.brick}%` }} /><span>{stock.brick}</span></div></td>
                  <td><div className="quant-mini-score"><i style={{ width: `${stock.doubleFive}%` }} /><span>{stock.doubleFive}</span></div></td>
                  <td className={stock.change >= 0 ? 'is-up' : 'is-down'}>{stock.change >= 0 ? '+' : ''}{stock.change.toFixed(1)}%</td>
                  <td><span className="quant-signal-badge">{stock.signal}</span></td>
                  <td><span className={`quant-risk-badge ${stock.risk === '正常' ? 'is-safe' : ''}`}>{stock.risk}</span></td>
                </tr>
              ))}</tbody>
            </table>
          </div>
          <div className="quant-table-footnote">信号于收盘后形成；页面本身不创建交易订单。</div>
        </section>
      )}
    </div>
  );
}
