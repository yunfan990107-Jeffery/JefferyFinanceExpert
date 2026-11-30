import React from 'react';
import { KINDS, money, useLedgerRemoval } from './InvestmentLedger';
import FundingPolicy from './FundingPolicy';
import HstechStrategy from './HstechStrategy';

const EVENT_TYPES = {schedule:'计划',gold_plan:'黄金周投计划 · 休市顺延',hstech_plan:'恒科周投计划 · 需符合估值条件',flow:'实际资金流水',release:'资金释放计划',reserve:'已预留',kept:'留在流动资金',fill:'买入已成交',sell:'卖出已成交 · 回款留池'};
const SCHEDULE_STATUS = {complete:'已到账',due:'今日到期',overdue:'未核实到账',upcoming:'待到期'};
const PAUSE_REASON = {overweight:'已超过目标权重',domestic_limit:'历史预算采用 20% 整组限制（现已取消）'};
const BUY_CONDITIONS = {
  us_dividend:'人民币复权价不高于 60 日均线时处理',
  yangtze:'达到复核后的单基线，再分批买入',
  icbc:'达到复核后的单基线，再分批买入',
  strategy:'资金留在策略一专用账户，等策略信号',
  hstech:'PE≤22才买入；PE≥25全部卖出，未触发时留在专属货基池',
};
const WEEKDAY_LABELS = ['周一','周二','周三','周四','周五','周六','周日'];
const GROUP_BY_FREQUENCY = { monthly:'scheduled', weekly:'weekly', conditional:'conditional', signal:'conditional', cash:'cash' };

function assetLabel(assets, id) {
  return assets.find(asset=>asset.id===id)?.label ?? id;
}

export function isActualRecord(event) {
  return event.type==='flow' || event.type==='fill' || event.type==='sell';
}

export function investmentEvents(data) {
  return data.manager?.calendar ?? [
    ...data.flows.map(item=>({...item,id:`flow:${item.id}`,type:'flow'})),
    ...data.reminders.map(item=>({...item,id:`plan:${item.kind}:${item.period}`,date:item.due,type:'schedule'})),
  ];
}

export function recordTitle(assets, event) {
  const label=event.asset ? assetLabel(assets,event.asset) : event.kind==='hstech_sale' ? '恒科卖出回款预留' : KINDS[event.kind];
  return `${label}${event.batch ? ` · 第 ${event.batch} 批` : ''}`;
}

function FundingAllocation({ assets, example, hstech, rules }) {
  const release = example.releases[0];
  const isBonus = example.kind==='bonus';
  const groups = {
    scheduled:{title:'月定投', rows:[]},
    weekly:{title:'周定投', rows:[]},
    conditional:{title:'条件买入', rows:[]},
    cash:{title:'留作流动资金', rows:[]},
    paused:{title:'本批不追加', rows:[]},
  };
  for (const asset of assets) {
    const amount = example.amounts[asset.id] ?? 0;
    if (amount>0) {
      const rule = rules?.[asset.id];
      let condition = BUY_CONDITIONS[asset.id];
      const eligible=asset.id==='hstech' && hstech?.action==='buy';
      if (asset.id==='hstech') condition=eligible
        ? `符合条件，可以按周买入 · PE ${Number(hstech.signal.pe).toFixed(2)}（${hstech.signal.date}）。到账后复核，${WEEKDAY_LABELS[rule?.weekday ?? 2]}分批。`
        : hstech?.action==='sell' ? '已达退出线，暂停周投并复核清仓；回款留池。'
        : hstech?.action==='hold' ? '估值未达买入线，本周暂停，资金继续预留。'
        : '待核实同口径估值，本周暂不买入。';
      if (asset.id==='gold') condition=`每${WEEKDAY_LABELS[rule?.weekday ?? 2]}分批，休市顺延。奖金按各批释放后再拆周投。`;
      if (asset.id==='us_dividend' && rule) condition=`人民币复权价不高于 ${rule.lookback_days} 日均线时买入，等待 ${rule.max_wait_months} 个月后复核。`;
      if (['nasdaq','sp500'].includes(asset.id)) condition=isBonus ? '奖金沿既定三批日期释放后安排。' : '每月工资到账后按本批预算投入。';
      const group = GROUP_BY_FREQUENCY[rule?.frequency] ??
        (asset.id==='cash' ? 'cash' : ['gold','hstech'].includes(asset.id) ? 'weekly' : ['nasdaq','sp500'].includes(asset.id) ? 'scheduled' : 'conditional');
      groups[group].rows.push({id:asset.id,label:asset.label,amount,note:condition});
    } else if (example.paused[asset.id]) {
      groups.paused.rows.push({id:asset.id,label:asset.label,amount:0,note:PAUSE_REASON[example.paused[asset.id]]});
    }
  }
  if (example.unallocated_cash>0) {
    groups.cash.rows.push({id:'unallocated',label:'暂留余额',amount:example.unallocated_cash});
  }
  return <section aria-label="下一笔资金分配" className="lt-funding-allocation">
    <div className="lt-funding-head">
      <div><h3>{isBonus ? '下一笔奖金怎么投' : '下一笔工资怎么投'}</h3>
        <p>{release.date} 计划投入{isBonus && ` · 第 ${release.batch} 批`} · 待核实到账</p></div>
      <div><strong>{money(release.amount)}</strong><span className="lt-badge">计划预算</span></div>
    </div>
    <div className="lt-funding-actions">{Object.entries(groups).filter(([,group])=>group.rows.length).map(([id,group])=>{
      const rows = <ul>{group.rows.map(row=><li key={row.id}><div><strong>{row.label}</strong>{row.note && <small>{row.note}</small>}</div>
        <b>{money(row.amount)}</b></li>)}</ul>;
      return id==='paused' ? <details key={id} className="lt-funding-group lt-funding-paused">
        <summary><strong>{group.title}</strong><span>{group.rows.length} 项 · {money(0)}</span></summary>{rows}
      </details> : <div key={id} className={'lt-funding-group lt-funding-'+id}>
        <div className="lt-funding-group-head"><h4>{group.title}</h4>
          {group.rows.length>1 && <span><small>本批总预算 </small><strong>{money(group.rows.reduce((sum,row)=>sum+row.amount,0))}</strong></span>}
        </div>
        {rows}
        {id==='weekly' && <WeeklySchedule example={example} rows={group.rows}/>}
      </div>;
    })}</div>
  </section>;
}

function WeeklySchedule({example, rows}) {
  const schedules=example.weekly_schedules ?? {gold:example.gold_schedule ?? []};
  const dates=[...new Set(rows.flatMap(row=>(schedules[row.id] ?? []).map(item=>item.date)))].sort();
  if (!dates.length) return <p className="lt-helper">到账后计算每周金额与日期。</p>;
  return <div className="lt-weekly-calendar"><p className="lt-helper">每周日期与本批分配金额。恒科每次需复核条件。</p>
    <table className="lt-weekly-table" aria-label="周定投日期与金额"><thead><tr><th>日期</th>
      {rows.map(row=><th key={row.id}>{row.id==='hstech' ? '恒科·达标时' : '黄金'}</th>)}</tr></thead>
      <tbody>{dates.map(day=><tr key={day}><td>{day}</td>{rows.map(row=>{
        const item=schedules[row.id]?.find(entry=>entry.date===day);
        return <td key={row.id}>{item ? money(item.amount) : '待计算'}</td>;
      })}</tr>)}</tbody></table>
  </div>;
}

function valuationNote(data, usable) {
  if (usable) return null;
  const valuations = Object.values(data.known_asset_valuations ?? {});
  if (valuations.length && valuations.length===data.assets.length) {
    const dates = valuations.flatMap(item=>[item.start_date ?? item.date,item.date]).sort();
    if (dates[0]!==dates.at(-1)) {
      const brokerDate = data.strategy_valuation?.date;
      const action = brokerDate && brokerDate<dates.at(-1) ? '补一张同日券商总资产截图，我来更新。' : '补齐同日估值后重算。';
      return `${valuations.length} 类持仓都已录入，估值日期跨 ${dates[0]} 至 ${dates.at(-1)}。${action}`;
    }
    if (!data.snapshots.length) return '各类持仓已录入，待建立首份完整组合快照。';
  }
  return '按已录入金额作分配参考。资金到账后，用同期完整估值重算。';
}

export function InvestmentManager({ data, refresh, refreshValuation, updating, refreshedAt }) {
  const manager = data.manager;
  if (!manager) return null;
  const pending = [...manager.pending].sort((a,b)=>b.next_amount-a.next_amount);
  const waiting = manager.waiting ?? [];
  const latest = manager.plans?.at(-1);
  const example = waiting.length ? null : manager.scenario;
  const note = valuationNote(data, manager.usable);
  const snapshot = data.snapshots.at(-1);
  const values = snapshot?.values ?? Object.fromEntries(Object.entries(data.known_asset_valuations ?? {})
    .map(([asset,item])=>[asset,item.value]));

  return <section className="lt-card lt-manager" aria-labelledby="lt-manager-title">
    <div className="lt-card-head"><div><h2 id="lt-manager-title">投资管家</h2>
      {refreshedAt && <p role="status">已更新 · {refreshedAt}</p>}</div>
      <div>
        <button type="button" className="lt-btn lt-secondary" disabled={updating!=null} onClick={refreshValuation}>
          {updating==='valuation' ? '正在更新恒科估值…' : '更新恒科估值'}
        </button>
        <button type="button" className="lt-btn lt-secondary" disabled={updating!=null} onClick={refresh}>
          {updating==='plan' ? '正在更新执行清单…' : '更新执行清单'}
        </button>
      </div>
    </div>
    {pending.length>0 && <div className="lt-table-wrap">
      <h3 className="lt-manager-action-title">{pending.some(item=>item.next_amount>0) ? '已到账资金怎么安排' : '待买资金已预留'}</h3>
      <table className="lt-table lt-allocation-table" aria-label="待买执行清单"><thead><tr>
        <th scope="col">资产与释放日</th><th scope="col">仍预留</th><th scope="col">今天可执行</th><th scope="col">待复核</th><th scope="col">怎么做</th>
      </tr></thead><tbody>{pending.map(item=><tr key={`${item.flow_id}:${item.batch}:${item.asset}`}>
        <th scope="row">{assetLabel(data.assets,item.asset)}<small>{item.date}</small></th>
        <td data-label="仍预留">{money(item.amount)}</td><td data-label="今天可执行"><strong>{money(item.next_amount)}</strong></td>
        <td data-label="待复核">{item.review_amount>0 ? money(item.review_amount) : '—'}</td>
        <td data-label="怎么做">{item.status}{item.signal && <small>{item.asset==='hstech' ? `PE ${item.signal.pe} · 买入线 ${item.rule?.entry_pe ?? manager.hstech?.entry_pe} / 退出线 ${item.rule?.exit_pe ?? manager.hstech?.exit_pe}` :
          `核对价 ${item.signal.price} / 参考值 ${item.signal.reference}`} · {item.signal.date}</small>}</td>
      </tr>)}</tbody></table>
    </div>}
    {example?.releases.length>0 && <FundingAllocation assets={data.assets} example={example} hstech={manager.hstech} rules={data.policy?.asset_rules}/>}
    <HstechStrategy manager={manager}/>
    {waiting.length>0 && <ul className="lt-calendar-events lt-manager-waiting">
      {waiting.map((item,index)=><li key={index}><div><strong>{KINDS[item.kind]}已到账 · 第 {item.batch} 批</strong>
        <small>{item.date} · {item.status}</small></div><b>{money(item.amount)}</b></li>)}
    </ul>}
    {!pending.length && !waiting.length && !example?.releases.length && <p className="lt-empty">还没有下一笔可分配的预算</p>}
    <FundingPolicy assets={data.assets} values={values} complete={Boolean(snapshot)} policy={data.policy}/>
    {note && <p className="lt-scope-note">{note}</p>}
    {latest && <details className="lt-execution-check">
      <summary>查看到账资金去向</summary>
      {[...manager.plans].reverse().map(plan=><details key={`${plan.flow_id}:${plan.batch}`} className="lt-execution-check">
        <summary>{plan.day} · {plan.kind==='hstech_sale' ? '恒科卖出回款' : KINDS[plan.kind]}第 {plan.batch} 批 · {money(plan.amount)}</summary>
        <p>{money(plan.kept)} 留在组合流动资金。估值日 {plan.valuation_day}。规则版本 {plan.policy_version || '历史记录待核实'}。</p>
        <ul>{plan.assets?.map(item=><li key={item.asset}>
          {assetLabel(data.assets,item.asset)} · 分配 {money(item.budget)} · 已成交 {money(item.paid)} · 仍预留 {money(item.reserved)}
          {item.overrun>0 && ` · 超出预算 ${money(item.overrun)}`}
        </li>)}</ul>
        <ul>{Object.entries(plan.paused).map(([id,reason])=>
          <li key={id}>{assetLabel(data.assets,id)} · {PAUSE_REASON[reason]} · 本批新增 {money(0)}</li>)}</ul>
      </details>)}
    </details>}
    <p className="lt-helper">已预留待买 {money(manager.reserved)} · 已登记成交 {money(manager.bought)}
      {example && ' · 到账后按最新持仓重算'}</p>
  </section>;
}

export function InvestmentRecords({ data, open, refresh, month, setMonth, filter, setFilter }) {
  const {feedback,setConfirm} = useLedgerRemoval(refresh);
  const calendar = investmentEvents(data);
  const monthEvents = calendar.filter(event=>event.date.startsWith(month));
  const shown = monthEvents.filter(event=>filter==='all' || isActualRecord(event)===(filter==='actual'))
    .sort((a,b)=>b.date.localeCompare(a.date));
  const total = type => monthEvents.filter(event=>event.type===type).reduce((sum,event)=>
    sum+(event.kind==='withdrawal' ? -event.amount : event.amount),0);
  function moveMonth(offset) {
    const day = new Date(`${month}-01T00:00:00Z`);
    day.setUTCMonth(day.getUTCMonth()+offset);
    setMonth(day.toISOString().slice(0,7));
  }
  return <section className="lt-card lt-calendar" aria-labelledby="lt-calendar-title">
    <div className="lt-card-head"><div><h2 id="lt-calendar-title">投资记录</h2>
      <p>按月回看到账、出金和成交，也可以查看计划与预留。</p></div>
      <div className="lt-record-actions">
        <button type="button" className="lt-btn lt-secondary" onClick={()=>open({type:'settings'})}>计划设置</button>
        <button type="button" className="lt-btn lt-secondary" onClick={()=>open({type:'flow'})}>登记流水</button>
      </div></div>
    {feedback}
    <div className="lt-calendar-nav">
      <button type="button" className="lt-btn lt-secondary" aria-label="上个月" onClick={()=>moveMonth(-1)}>‹</button>
      <input type="month" aria-label="投资记录月份" value={month} onChange={event=>event.target.value && setMonth(event.target.value)}/>
      <button type="button" className="lt-btn lt-secondary" aria-label="下个月" onClick={()=>moveMonth(1)}>›</button>
      <button type="button" className="lt-link" onClick={()=>setMonth(data.today.slice(0,7))}>本月</button>
    </div>
    <div className="lt-manager-totals">
      <div><span>所选月份净入金</span><strong>{money(total('flow'))}</strong></div>
      <div><span>所选月份已成交买入</span><strong>{money(total('fill'))}</strong></div>
    </div>
    <div className="lt-range" aria-label="记录筛选">{[['actual','实际流水与成交'],['plan','计划与预留'],['all','全部']].map(([id,label])=>
      <button type="button" key={id} aria-pressed={filter===id} onClick={()=>setFilter(id)}>{label}</button>)}</div>
    {shown.length===0 ? <p className="lt-empty">所选月份暂无这类记录。</p> : <ul className="lt-calendar-events">
      {shown.map(event=>{
        const flow = event.type==='flow' ? data.flows.find(item=>`flow:${item.id}`===event.id) : null;
        const reminder = event.type==='schedule' && ['due','overdue'].includes(event.status)
          ? data.reminders.find(item=>item.due===event.date && item.kind===event.kind) : null;
        return <li key={event.id}>
        <div><strong>{recordTitle(data.assets,event)}</strong>
          <small>{event.date} · {EVENT_TYPES[event.type]}{event.status && ` · ${SCHEDULE_STATUS[event.status] ?? event.status}`}</small></div>
        <div className="lt-record-amount"><b>{event.kind==='withdrawal' ? '−' : ''}{money(event.amount)}</b>
          {flow && <details className="lt-execution-check"><summary>流水详情</summary>
            {flow.note && <p>{flow.note}</p>}{flow.period && <p>对应计划 {flow.period}</p>}
            <div className="lt-row-actions"><button type="button" className="lt-link" onClick={()=>open({type:'flow',record:flow})}>编辑</button>
              <button type="button" className="lt-link" onClick={()=>setConfirm({path:'/flows/'+flow.id,label:flow.date+' '+KINDS[flow.kind]})}>删除</button></div>
          </details>}
          {reminder && <button type="button" className="lt-link" onClick={()=>open({type:'flow',reminder})}>登记本期{KINDS[reminder.kind]}</button>}
        </div>
      </li>;})}
    </ul>}
  </section>;
}
