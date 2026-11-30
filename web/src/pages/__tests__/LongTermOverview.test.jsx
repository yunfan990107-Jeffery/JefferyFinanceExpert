import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, test, vi } from 'vitest';
import LongTermInvesting from '../LongTermInvesting';
import { apiRequest } from '../../api';
import { portfolioAllocation } from '../longTerm/AllocationPanel';
import FundingPolicy from '../longTerm/FundingPolicy';

vi.mock('../../api', () => ({ apiRequest: vi.fn() }));
afterEach(() => {
  cleanup(); vi.resetAllMocks(); window.history.replaceState({}, '', '/');
  window.sessionStorage.removeItem('long-term-investment-records-view');
});
const base = {
  today:'2026-11-30',
  assets:[{id:'nasdaq',label:'纳斯达克 100',target:18,group:'全球权益'},
    {id:'cash',label:'人民币货基',target:20,group:'组合流动资金'},
    {id:'strategy',label:'策略一 · D23',target:12,group:'境内权益'}],
  summary:{value:null,principal:null,gain:null,xirr:null,xirr_note:'先记录一份持仓快照。'},
  snapshots:[],flows:[],timeline:[],
  reminders:[{kind:'salary',status:'due',due:'2026-11-30',period:'2026-11',amount:20000,paid:0,remaining:20000}],
  settings:{salary_amount:20000,salary_day:31,bonus_amount:300000,bonus_month:2,bonus_day:31},
};
const manager = {usable:false,pending:[],reserved:0,bought:0,waiting:[],scenario:null,calendar:[],observations:[]};

test('loads the saved ledger first and retains it when an explicit valuation refresh fails',async()=>{
  apiRequest.mockResolvedValueOnce({...base,manager});
  apiRequest.mockRejectedValueOnce(new Error('估值更新超时'));
  render(<LongTermInvesting/>);
  await screen.findByRole('region',{name:'持仓与目标对照'});
  expect(apiRequest.mock.calls).toEqual([['/api/long-term']]);
  fireEvent.click(screen.getByRole('button',{name:'更新恒科估值'}));
  expect(await screen.findByRole('alert')).toHaveTextContent('估值更新超时');
  expect(screen.getByRole('region',{name:'持仓与目标对照'})).toBeVisible();
  expect(screen.getByRole('region',{name:'收益走势'})).toBeVisible();
});

test('keeps allocation full width and places performance last',async()=>{
  apiRequest.mockResolvedValue({...base,manager});render(<LongTermInvesting/>);
  const allocation=await screen.findByRole('region',{name:'持仓与目标对照'});
  const performance=screen.getByRole('region',{name:'收益走势'});
  const investment=screen.getByRole('region',{name:'投资管家'});
  expect(allocation.compareDocumentPosition(investment)&Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(investment.compareDocumentPosition(performance)&Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(performance.parentElement.lastElementChild).toBe(performance);
});

test('groups eligible HSTECH with gold under weekly investing and keeps monthly and conditional separate',async()=>{
  apiRequest.mockResolvedValue({...base,assets:[...base.assets,{id:'hstech',label:'恒生科技',target:5},{id:'gold',label:'黄金',target:20}],
    manager:{...manager,hstech:{action:'buy',signal:{pe:16.36,date:'2026-11-23'},reserved_cash:0},
      scenario:{kind:'salary',releases:[{date:'2026-11-30',amount:30000,batch:1}],amounts:{nasdaq:1000,hstech:2000,gold:7000},paused:{},
        gold_schedule:[{date:'2026-12-02',amount:1750},{date:'2026-12-09',amount:1750},{date:'2026-12-16',amount:1750},{date:'2026-12-23',amount:1750}]}}});
  render(<LongTermInvesting/>);
  expect(await screen.findByText('周定投')).toBeVisible();
  expect(screen.getByText('月定投')).toBeVisible();
  expect(screen.queryByText('买点已满足 · 到账后复核')).toBeNull();
  const weekly=screen.getByText('周定投').closest('.lt-funding-group');
  expect(within(weekly).getByText('恒生科技')).toBeVisible();
  expect(within(weekly).getByText('黄金',{selector:'strong'})).toBeVisible();
  expect(within(weekly).getByText(/符合条件，可以按周买入/)).toBeVisible();
  expect(screen.queryByText('先留资金，等买点')).toBeNull();
  expect(screen.getByText(/2026-12-02/)).toBeVisible();
});

test('shows the confirmed ICBC target rather than turning research candidates into holdings', () => {
  render(<FundingPolicy assets={[{id:'yangtze',label:'长江电力',target:4},{id:'icbc',label:'工商银行 A 股',target:4}]}
    values={{yangtze:0,icbc:0}} complete={false} policy={{confirmed_on:'2026-11-14',bank_asset:'icbc'}}/>);
  fireEvent.click(screen.getByText('分配规则与集中度'));
  expect(screen.getByText('已确认执行 · 2026-11-14：长江电力 4% + 工商银行 A 股 4%。')).toBeVisible();
  expect(screen.queryByText(/农业银行/)).toBeNull();
});

test('shows the adopted HSTECH rules and sale advice without requiring a new salary', async () => {
  apiRequest.mockResolvedValue({...base,assets:[...base.assets,{id:'hstech',label:'恒生科技 · 估值战术池',target:5,group:'中港权益'}],
    policy:{cash_target:15,hstech_target:5},manager:{...manager,hstech:{action:'sell',entry_pe:22,exit_pe:25,
      securities_value:30000,reserved_cash:5000,sell_value:30000,
      signal:{pe:25,date:'2026-11-27',source:'https://etf.whatsid.me/indices/valuation'}}}});
  render(<LongTermInvesting/>);
  const card=await screen.findByRole('region',{name:'恒科战术资金池'});
  expect(within(card).getByText(/估值已回归：复核持仓后全部卖出/)).toBeVisible();
  expect(within(card).getByText('恒科目标 5% · 核心货基目标 15%')).toBeVisible();
  expect(within(card).getByText(/2026-11-27/)).toBeVisible();
});

test('assigns verified waiting cash to the HSTECH pool without counting total assets twice', () => {
  const data={...base,assets:[{id:'cash',target:15},{id:'hstech',target:5}],
    known_asset_valuations:{cash:{date:'2026-11-30',value:100000},hstech:{date:'2026-11-30',value:20000}},
    manager:{...manager,usable:true,pending:[{asset:'hstech',amount:5000}]}};
  const allocation=portfolioAllocation(data,null);
  expect(allocation.values.cash).toBe(95000);
  expect(allocation.values.hstech).toBe(25000);
  expect(allocation.total).toBe(120000);
});
const tracked = {...base,
  summary:{...base.summary,value:126000,principal:120000,gain:6000,xirr:.08,start:'2026-01-01'},
  snapshots:[{date:'2026-01-01',value:100000,reserve:0,values:{nasdaq:100000,cash:0,strategy:0}},
    {date:'2026-11-10',value:126000,reserve:0,values:{nasdaq:100000,cash:26000,strategy:0}}],
  timeline:[{date:'2026-01-01',value:100000,principal:100000,gain:0},
    {date:'2026-11-10',value:126000,principal:120000,gain:6000}],
};

test('shows the curve and holdings together with two destinations and no manual budget form', async () => {
  apiRequest.mockResolvedValue({...tracked,manager});
  render(<LongTermInvesting />);
  const nav = await screen.findByRole('navigation',{name:'长期投资页面视图'});
  expect(within(nav).getAllByRole('button').map(button=>button.textContent)).toEqual(['投资总览','投资记录']);
  expect(screen.getByRole('region',{name:'收益走势'})).toBeVisible();
  expect(screen.getByRole('table',{name:'资产配置对照'})).toBeVisible();
  expect(screen.getByRole('region',{name:'投资管家'})).toBeVisible();
  expect(screen.getByRole('img',{name:'投资净增值曲线'})).toBeVisible();
  expect(screen.queryByText('高级选项 · 手动情景试算')).toBeNull();
  expect(screen.queryByRole('button',{name:'生成执行清单'})).toBeNull();
  expect(screen.queryByRole('region',{name:'收益摘要'})).toBeNull();
});

test('shows confirmed valuations against targets while leaving unknown holdings unvalued', async () => {
  apiRequest.mockResolvedValue({...base,strategy_valuation:{date:'2026-11-09',value:28888.80,
    securities:23456.70,cash:5432.10,available_cash:4321.09}});
  render(<LongTermInvesting />);
  const row = await screen.findByRole('row',{name:/策略一 · D23/});
  for (const text of ['¥28,888.8','100.00%','12%','+88.00 个百分点','2026-11-09']) {
    expect(within(row).getByText(text)).toBeVisible();
  }
  expect(within(screen.getByRole('row',{name:/纳斯达克/})).getByText('待录入')).toBeVisible();
  fireEvent.click(screen.getByRole('button',{name:'策略一市值拆分'}));
  expect(screen.getByText(/¥4,321.09/)).toBeVisible();
});

test('keeps independently dated assets visible on the overview', async () => {
  apiRequest.mockResolvedValue({...base,assets:[...base.assets,{id:'gold',label:'黄金',target:20,group:'分散资产'}],
    asset_valuations:{cash:{date:'2026-11-10',value:23456.78},gold:{date:'2026-11-11',value:6543.21}}});
  render(<LongTermInvesting />);
  const table = await screen.findByRole('table',{name:'资产配置对照'});
  for (const text of ['¥23,456.78','¥6,543.21','2026-11-10','2026-11-11']) {
    expect(within(table).getByText(text)).toBeVisible();
  }
});

test('shows a truthful curve empty state and a valuation action without plotting account floating pnl', async () => {
  apiRequest.mockResolvedValue({...base,manager:{...manager,observations:[
    {asset:'strategy',date:'2026-11-09',amount:-500,label:'策略一券商总盈亏'}]}});
  render(<LongTermInvesting />);
  const panel = await screen.findByRole('region',{name:'收益走势'});
  expect(within(panel).getByText('收益曲线待积累')).toBeVisible();
  expect(within(panel).getByText('0 / 2')).toBeVisible();
  expect(within(panel).getByText(/同一天全部账户/)).toBeVisible();
  fireEvent.click(within(panel).getByText('已披露账户盈亏 · 原账户累计口径'));
  expect(within(panel).getByText('策略一券商总盈亏')).toBeVisible();
  expect(within(panel).queryByRole('img',{name:'投资净增值曲线'})).toBeNull();
  fireEvent.click(within(panel).getByRole('button',{name:'记录完整估值'}));
  expect(screen.getByRole('dialog')).toBeVisible();
});

test('records a genuine snapshot from the overview without recording a trade', async () => {
  let saved = false;
  apiRequest.mockImplementation(async (url,options) => {
    if (url.includes('/snapshots/')) {
      saved = true;
      expect(JSON.parse(options.body).values).toEqual({nasdaq:'50000',cash:'0',strategy:'0'});
      return {ok:true};
    }
    return saved ? {...base,snapshots:[{date:'2026-11-30',value:50000,reserve:0,values:{nasdaq:50000,cash:0,strategy:0}}],
      summary:{value:50000,principal:50000,gain:0,xirr:null},
      timeline:[{date:'2026-11-30',value:50000,principal:50000,gain:0}]} : base;
  });
  render(<LongTermInvesting />);
  fireEvent.click(await screen.findByRole('button',{name:'记录完整估值'}));
  const dialog = screen.getByRole('dialog');
  for (const [label,value] of [['纳斯达克 100','50000'],['人民币货基','0'],['策略一 · D23','0']]) {
    fireEvent.change(within(dialog).getByLabelText(label),{target:{value}});
  }
  fireEvent.click(within(dialog).getByRole('button',{name:'保存快照'}));
  await waitFor(()=>expect(screen.queryByRole('dialog')).toBeNull());
  expect(screen.getByText('1 / 2')).toBeVisible();
  expect(apiRequest.mock.calls.some(([url,options])=>url.includes('/flows/') && options?.method==='PUT')).toBe(false);
});

test('switches real return charts directly on overview and restores a short empty range', async () => {
  apiRequest.mockResolvedValue(tracked);
  render(<LongTermInvesting />);
  expect(await screen.findByRole('img',{name:'投资净增值曲线'})).toBeVisible();
  expect(screen.getByText('8.00%')).toBeVisible();
  fireEvent.click(screen.getByRole('button',{name:'累计收益率曲线'}));
  expect(screen.getByRole('img',{name:'按累计净投入计算的收益率曲线'})).toBeVisible();
  expect(screen.getByText('5%')).toBeVisible();
  fireEvent.click(screen.getByRole('button',{name:'资产与本金'}));
  expect(screen.getByRole('img',{name:'真实市值与本金曲线'})).toBeVisible();
  fireEvent.click(screen.getByRole('button',{name:'近3个月'}));
  expect(screen.getByText('所选时间范围内的快照不足')).toBeVisible();
  fireEvent.click(screen.getByRole('button',{name:'查看全部日期'}));
  expect(screen.getByRole('img',{name:'真实市值与本金曲线'})).toBeVisible();
});

test('does not present external contributions as investment gain', async () => {
  apiRequest.mockResolvedValue({...tracked,summary:{...tracked.summary,value:120000,principal:120000,gain:0,xirr:0},
    timeline:[tracked.timeline[0],{date:'2026-11-10',value:120000,principal:120000,gain:0}]});
  render(<LongTermInvesting />);
  const panel = await screen.findByRole('region',{name:'收益走势'});
  expect(within(panel).getByRole('img',{name:'投资净增值曲线'})).toBeVisible();
  const metric = within(panel).getByText('净增值',{selector:'.lt-metric > span'}).closest('.lt-metric');
  expect(within(metric).getByText('¥0')).toBeVisible();
});

test.each(['performance','holdings'])('keeps the old %s link usable as unified overview', async view => {
  window.history.replaceState({},'',`/?invest=${view}`);
  apiRequest.mockResolvedValue(tracked);
  render(<LongTermInvesting />);
  expect(await screen.findByRole('region',{name:'收益走势'})).toBeVisible();
  expect(screen.getByRole('table',{name:'资产配置对照'})).toBeVisible();
});

test('preserves record filters and selected month when returning to overview', async () => {
  apiRequest.mockResolvedValue(base);
  render(<LongTermInvesting />);
  const nav = await screen.findByRole('navigation',{name:'长期投资页面视图'});
  fireEvent.click(within(nav).getByRole('button',{name:'投资记录'}));
  fireEvent.click(screen.getByRole('button',{name:'上个月'}));
  fireEvent.click(screen.getByRole('button',{name:'计划与预留'}));
  fireEvent.click(within(nav).getByRole('button',{name:'投资总览'}));
  expect(screen.getByRole('button',{name:'策略研究'})).toBeVisible();
  fireEvent.click(within(nav).getByRole('button',{name:'投资记录'}));
  expect(screen.getByLabelText('投资记录月份')).toHaveValue('2026-10');
  expect(screen.getByRole('button',{name:'计划与预留'})).toHaveAttribute('aria-pressed','true');
});

test('retains individual allocation rules and baseline budgets on overview', async () => {
  const assets = [...base.assets,{id:'yangtze',label:'长江电力',target:4,group:'境内权益'},
    {id:'icbc',label:'工商银行 A 股',target:4,group:'境内权益'}];
  apiRequest.mockResolvedValue({...base,assets,known_asset_valuations:{strategy:{date:'2026-11-30',value:80000},
    cash:{date:'2026-11-30',value:20000}},manager:{...manager,scenario:{kind:'salary',
      releases:[{batch:1,date:'2026-11-30',amount:20000}],unallocated_cash:0,
      amounts:{nasdaq:16000,cash:2000,strategy:0,yangtze:1000,icbc:1000},paused:{strategy:'overweight'}}}});
  render(<LongTermInvesting />);
  const panel = await screen.findByRole('region',{name:'投资管家'});
  const allocation = within(panel).getByRole('region',{name:'下一笔资金分配'});
  expect(within(allocation).getByText('长江电力')).toBeVisible();
  expect(within(allocation).getByText('工商银行 A 股')).toBeVisible();
  expect(within(allocation).getAllByText('达到复核后的单基线，再分批买入')).toHaveLength(2);
  fireEvent.click(within(panel).getByText(/分配规则与集中度/));
  expect(within(panel).getByText(/中港合计不再作为买入门槛/)).toBeVisible();
});

test('keeps research separate from real returns and returns to overview', async () => {
  const record = {name:'按缺口补仓',mwr:.12,principal:500000,gain:10000,mdd:.15,sharpe:1.3,
    path:{date:['2010-07-30','2026-07-31'],nav:[1,2]}};
  apiRequest.mockImplementation(url=>Promise.resolve(url.endsWith('/research')
    ? {start:'2010-07-30',end:'2026-07-31',cohorts:[],records:[record],archive:{mwr:.13}} : base));
  render(<LongTermInvesting />);
  fireEvent.click(await screen.findByRole('button',{name:'策略研究'}));
  expect(await screen.findByRole('img',{name:'历史回测净值曲线'})).toBeVisible();
  expect(screen.getByText(/以下归档回测采用原中港 20%/)).toBeVisible();
  fireEvent.click(screen.getByRole('button',{name:'回到投资总览'}));
  expect(screen.getByRole('region',{name:'收益走势'})).toBeVisible();
});

test('a due reminder opens the real flow form with its original period', async () => {
  apiRequest.mockResolvedValue(base);
  render(<LongTermInvesting />);
  fireEvent.click(await screen.findByRole('button',{name:'投资记录'}));
  fireEvent.click(screen.getByRole('button',{name:'计划与预留'}));
  fireEvent.click(screen.getByRole('button',{name:'登记本期工资投入'}));
  const dialog = screen.getByRole('dialog');
  expect(within(dialog).getByLabelText('金额（元）')).toHaveValue(20000);
  expect(within(dialog).getByLabelText('对应计划月份')).toHaveValue('2026-11');
});

test('preserves rollback when saving an old bonus step fails', async () => {
  let fail;
  apiRequest.mockImplementation(url => url.includes('/batches/')
    ? new Promise((_,reject)=>{fail=reject;})
    : Promise.resolve({...base,bonus_batches:[{id:'bonus1',batch:1,due:'2026-11-30',complete:false}]}));
  render(<LongTermInvesting />);
  fireEvent.click(await screen.findByRole('button',{name:'投资记录'}));
  fireEvent.click(screen.getByText('原有奖金批次记录'));
  const step = screen.getByRole('checkbox',{name:/第 1 批/});
  fireEvent.click(step);
  expect(step).toBeChecked();
  fail(new Error('保存失败'));
  await screen.findByRole('alert');
  expect(step).not.toBeChecked();
});
