import React, { useState } from 'react';
import { money, pct } from './InvestmentLedger';
import FundingPolicy from './FundingPolicy';

function ComparisonRow({ asset }) {
  const gap = asset.weight == null ? null : Number((asset.weight - asset.target).toFixed(2));
  const direction = gap > 0 ? '高于目标' : gap < 0 ? '低于目标' : '接近目标';
  const {date, start_date: start} = asset.valuation ?? {};
  const valuationDates = start && start!==date ? `${start} 至 ${date}` : date;
  return <tr>
    <th scope="row">{asset.label}<small>{asset.group}</small>{['gold','hstech'].includes(asset.id) && <small>{asset.id==='gold' ? '每周三定投 · 休市顺延' : '每周三定投 · 估值达标才买'}</small>}</th>
    <td>{asset.valuation ? <><strong>{money(asset.valuation.value)}</strong><small>{valuationDates}</small>
      {asset.valuation.reserved_cash>0 && <small>含专属待买 {money(asset.valuation.reserved_cash)}</small>}</> :
      <span className="lt-badge">待录入</span>}</td>
    <td data-label="占比 / 目标">
      <div className="lt-weight-label"><strong>{pct(asset.weight)}</strong><span aria-hidden="true">/</span><span>{asset.target}%</span></div>
      <div className="lt-track" aria-hidden="true">
        <i style={{width:`${asset.weight ?? 0}%`}}/><b style={{left:`min(calc(100% - 2px), ${asset.target}%)`}}/>
      </div>
    </td>
    <td data-label="与目标差距">{gap == null ? '—' : <>
      <strong className={gap > 0 ? 'lt-gap-over' : gap < 0 ? 'lt-gap-under' : ''}>
        {gap > 0 ? '+' : ''}{gap.toFixed(2)} 个百分点
      </strong><small>{direction}</small>
    </>}</td>
  </tr>;
}

export function portfolioAllocation(data, snapshot) {
  const strategy = data.strategy_valuation;
  const valuations = data.known_asset_valuations ?? {...data.asset_valuations, ...(strategy && {strategy})};
  const assets = data.assets.map(asset => ({...asset, valuation: snapshot
    ? {date:snapshot.date, value:snapshot.values[asset.id] ?? 0}
    : valuations[asset.id],
  }));
  const reserved={};
  if (data.manager?.usable) {
    for (const row of data.manager.pending ?? []) reserved[row.asset]=(reserved[row.asset] ?? 0)+row.amount;
  }
  const assigned=Object.values(reserved).reduce((sum,value)=>sum+value,0);
  const cash=assets.find(asset=>asset.id==='cash');
  if (assigned>0 && cash?.valuation && assigned<=cash.valuation.value) {
    cash.valuation={...cash.valuation,value:cash.valuation.value-assigned};
    for (const asset of assets) {
      if (reserved[asset.id]) asset.valuation={...(asset.valuation ?? {date:snapshot?.date}),
        value:(asset.valuation?.value ?? 0)+reserved[asset.id],reserved_cash:reserved[asset.id]};
    }
  }
  const confirmed = assets.filter(asset => asset.valuation);
  const values = Object.fromEntries(confirmed.map(asset => [asset.id, asset.valuation.value]));
  const total = Object.values(values).reduce((sum,value) => sum+value, 0);
  const missing = assets.length - confirmed.length;
  const rows = assets
    .filter(asset => !snapshot || asset.target > 0 || asset.valuation.value > 0)
    .map(asset => ({...asset, weight:total && asset.valuation ? asset.valuation.value/total*100 : null}))
    .sort((a,b) => Number(b.weight!=null)-Number(a.weight!=null) ||
      Math.abs((b.weight ?? 0)-b.target)-Math.abs((a.weight ?? 0)-a.target));
  return {assets, rows, values, total, confirmed, missing, strategy, fundValue:valuations.strategy?.fund_value};
}

export default function AllocationPanel({ data, snapshot, open, showResearch }) {
  const [confirmedOnly, setConfirmedOnly] = useState(false);
  const {assets,rows,values,total,confirmed,missing,strategy,fundValue} = portfolioAllocation(data,snapshot);
  const showStrategyDetail = !snapshot ? strategy || fundValue!=null : strategy && strategy.date===snapshot.date && strategy.value===values.strategy;
  const [strategyOpen, setStrategyOpen] = useState(false);

  return <div className="lt-managed-allocation">
    <section className="lt-card lt-allocation" aria-labelledby="lt-allocation-title">
      <div className="lt-card-head"><div>
        <h2 id="lt-allocation-title">持仓与目标对照</h2>
        <p>{snapshot ? `${snapshot.date} 完整快照 · 人民币` : '逐项展示最近录入的人民币估值'}</p></div>
        <button type="button" className="lt-btn lt-secondary" onClick={showResearch}>策略研究</button>
      </div>
      <div className="lt-allocation-summary">
        <div><span>{snapshot ? '组合总市值' : '已录入资产合计'}</span><strong>{confirmed.length ? money(total) : '—'}</strong></div>
        <div><span>{snapshot ? '配置口径' : '录入进度'}</span><strong>{snapshot ? '完整组合' : `${confirmed.length} / ${assets.length} 类`}</strong></div>
        <button type="button" className="lt-btn lt-secondary" onClick={()=>open({type:'snapshot'})}>记录持仓</button>
      </div>
      {!snapshot && <p className="lt-scope-note">占比和差距只按已录入金额计算，估值日期可能不同。待录入项的实际市值仍未知。</p>}
      {data.manager?.usable && data.manager.pending?.length>0 && <p className="lt-scope-note">配置金额包含各资产已确认的专属待买现金，已从核心货基中扣除归属；总资产不重复计算。</p>}
      <div className="lt-allocation-tools">
        <span className="lt-allocation-key"><i/>当前占比 <b/>目标占比</span>
        <span className="lt-helper">按偏离程度排序</span>
        {missing > 0 && <button type="button" className="lt-link" aria-pressed={confirmedOnly}
          onClick={()=>setConfirmedOnly(!confirmedOnly)}>{confirmedOnly ? '显示全部资产' : '只看已录入'}</button>}
      </div>
      <div className="lt-table-wrap">
        <table className="lt-table lt-allocation-table" aria-label="资产配置对照">
          <thead><tr><th scope="col">资产</th><th scope="col">配置金额</th><th scope="col">占比 / 目标</th><th scope="col">与目标差距</th></tr></thead>
          <tbody>{rows.filter(asset=>!confirmedOnly || asset.valuation).map(asset => <ComparisonRow key={asset.id} asset={asset}/>)}</tbody>
        </table>
      </div>
      {showStrategyDetail && <div className="lt-strategy-detail">
        <button type="button" className="lt-link" aria-expanded={strategyOpen} aria-controls="lt-strategy-detail"
          onClick={()=>setStrategyOpen(!strategyOpen)}>策略一市值拆分</button>
        {strategyOpen && <p id="lt-strategy-detail" className="lt-helper">
          {strategy && <>券商证券 {money(strategy.securities)} · 专用现金 {money(strategy.cash)}（其中可用 {money(strategy.available_cash)}）</>}
          {!snapshot && fundValue!=null && <>{strategy && ' · '}场外主动基金 {money(fundValue)}</>}
        </p>}
      </div>}
      <FundingPolicy assets={assets} values={values} complete={Boolean(snapshot)} policy={data.policy}/>
    </section>
  </div>;
}
