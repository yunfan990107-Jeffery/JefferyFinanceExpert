import React from 'react';

export default function RecommendationCard({ pick, onOpen, full = false }) {
  return <article className={`card picks-recommendation ${full ? 'picks-recommendation-full' : 'picks-summary-card'}`}>
    <header className="picks-stock-heading"><div><span className="picks-eyebrow">{pick.asset_type==='etf'?'ETF':'主板股票'}{pick.industry ? ` · ${pick.industry}` : ''}</span>
      <h3>{onOpen ? <button type="button" className="picks-name-button" aria-label={`${pick.name} 查看K线`} onClick={()=>onOpen('chart')}>{pick.name} <span aria-hidden="true">↗</span></button> : pick.name}</h3>
      <small className="picks-code">{pick.ts_code} · 观察建议</small></div>
      <div className="picks-reference"><strong>¥{pick.reference_close.toFixed(3)}</strong><small>{pick.reference_date} 收盘参考价</small></div></header>
    <p className="picks-thesis">{pick.thesis}</p>
    <dl className="picks-card-keypoints"><div><dt>参与前提</dt><dd>{pick.entry_condition}</dd></div><div className="picks-key-risk"><dt>关键风险</dt><dd>{pick.risks[0]}</dd></div></dl>
    {!full && onOpen && <div className="picks-card-actions"><button type="button" className="btn" onClick={()=>onOpen('chart')}>看 K 线</button>
      <button type="button" className="picks-secondary-button" onClick={()=>onOpen('research')}>查看分析</button>
      <button type="button" className="picks-secondary-button" onClick={()=>onOpen('performance')}>后续表现</button></div>}
    {full && <><span className="picks-strategy">{pick.strategy}</span>
      <dl className="picks-research-grid"><div><dt>技术依据</dt><dd>{pick.technical}</dd></div><div><dt>基本面</dt><dd>{pick.fundamentals}</dd></div><div><dt>新闻与事件</dt><dd>{pick.news_summary}</dd></div></dl>
      <dl className="picks-conditions"><div><dt>失效条件</dt><dd>{pick.invalidation}</dd></div><div><dt>退出依据</dt><dd>{pick.exit_condition}</dd></div></dl>
      <details className="picks-evidence"><summary>风险与来源 · {pick.sources.length} 条来源</summary><ul>{pick.risks.map((risk,i)=><li key={i}>{risk}</li>)}</ul>
        <ul>{pick.sources.map((source,i)=><li key={i}><a href={source.url} target="_blank" rel="noopener noreferrer">{source.title}</a>{source.published_date&&<small> · {source.published_date}</small>}</li>)}</ul></details></>}
  </article>;
}
