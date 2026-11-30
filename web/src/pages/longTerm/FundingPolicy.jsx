import React from 'react';
import { pct } from './InvestmentLedger';

const DOMESTIC = new Set(['strategy','yangtze','icbc','other_cn','hstech']);

export default function FundingPolicy({ assets, values, complete, policy }) {
  const total = Object.values(values).reduce((sum,value)=>sum+value,0);
  const domestic = Object.entries(values).filter(([asset])=>DOMESTIC.has(asset))
    .reduce((sum,[,value])=>sum+value,0);
  const target = assets.filter(asset=>DOMESTIC.has(asset.id)).reduce((sum,asset)=>sum+asset.target,0);
  const weight = total>0 ? domestic/total*100 : null;
  const stocks = ['yangtze',policy?.bank_asset].map(id=>assets.find(asset=>asset.id===id));
  return <details className="lt-execution-check lt-funding-policy">
    <summary>分配规则与集中度{weight!=null && ` · 中港归组 ${pct(weight)}${weight>target ? '，高于目标' : ''}`}</summary>
    {(policy?.bank_confirmed_on ?? policy?.confirmed_on) && stocks.every(Boolean) && <p className="lt-helper">
      {`已确认执行 · ${policy.bank_confirmed_on ?? policy.confirmed_on}：${stocks.map(asset=>`${asset.label} ${asset.target}%`).join(' + ')}。`}
    </p>}
    <p>超配资产暂停追加，低配资产按各自缺口分配，已预留资金也计入对应资产。中港合计不再作为买入门槛。</p>
    <p>长江电力、工商银行按各自目标缺口预留；达到复核后的单基线，再按 25% / 35% / 40% 分批，相邻两批至少隔 20 个该标的交易日。</p>
    {assets.some(asset=>asset.id==='gold') && <p>黄金目标20%，采用每周三定投，休市顺延。预算只分配到账后的日期，四次分四份、五次分五份；奖金各批释放后再按周安排，超配暂停。</p>}
    {assets.some(asset=>asset.id==='hstech') && <p>恒科目标5%，核心货基目标15%。每周三定投，PE≤22才买、PE≥25清仓；不达标暂停并预留，恢复后仍按周分批，回款留在恒科池。</p>}
    {weight!=null && <p>{complete ? '完整组合快照' : '按已录入估值'}：中港归组 {pct(weight)}，目标合计 {pct(target)}。
      {weight>target && '新增资金优先补足其他低配类别；两只股票仍按各自缺口和买点安排。'}
      归组包含策略一专用现金，混合基金未穿透，不等于实际股票风险敞口。</p>}
  </details>;
}
