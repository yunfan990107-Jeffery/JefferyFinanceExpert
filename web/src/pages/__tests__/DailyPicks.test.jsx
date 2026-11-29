import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import DailyPicks from '../DailyPicks';

vi.mock('../recommendations/PerformanceChart', () => ({ default: ({ data }) =>
  <div role="img" aria-label="推荐后双口径涨跌曲线">{data.curve.length} 个日期</div> }));
vi.mock('../recommendations/RecommendationCharts', () => ({default:({pick})=><div role="region" aria-label="候选行情图">{pick.ts_code} K线、KDJ、量能与砖型图</div>}));

afterEach(() => { cleanup(); vi.unstubAllGlobals(); window.history.replaceState({}, '', '/'); });
beforeEach(()=>vi.stubGlobal('scrollTo',vi.fn()));

const pick = { id:'r1-600000.SH', ts_code:'600000.SH', name:'测试股票',asset_type:'stock',
  strategy:'测试策略', reference_close:10,reference_date:'2026-11-09',thesis:'入选理由',
  technical:'技术证据',fundamentals:'基本面证据',news_summary:'新闻证据',entry_condition:'参与条件',
  invalidation:'失效条件',exit_condition:'退出依据',risks:['风险'],
  sources:[{title:'公司公告',url:'https://www.sse.com.cn/',published_date:'2026-11-09'}] };
const report = { id:'r1',report_date:'2026-11-09',market_as_of:'2026-11-09',published_at:'2026-11-09T20:40:00+08:00',
  revision:1,status:'complete',market_summary:'市场摘要',limitations:[],candidates:[pick] };
const metrics = { latest_return:.1,max_drawdown:.05,horizons:{'5':null,'10':null,'20':null} };

function respond(latest, history = []) {
  vi.stubGlobal('fetch', vi.fn(async (url) => ({ok:true,json:async () => ({data:
    url.endsWith('/latest') ? latest : url.includes('/history') ? history : url.includes('/records') ? {items:history.flatMap(r=>r.candidates.map(p=>({...p,report_id:r.id,report_date:r.report_date,revision:r.revision,performance:{next_open:metrics}}))),total:history.length,has_more:false} : url.endsWith('/status') ?
      {status:'complete',message:'推荐行情更新完成',expected_through:'2026-11-10'} :
      url.includes('/versions') ? [report] : url.includes('/reports/') ? report : {recommendation_id:pick.id,reference:{...metrics,baseline_date:'2026-11-09',baseline_price:10},
        next_open:{...metrics,baseline_date:'2026-11-10',baseline_price:11},basis:'复权价格观察；不代表实际成交',
        trigger_status:'未核验触发',warnings:[],curve:[{day:'2026-11-09',reference_return:0,next_open_return:null}]}
  }) })));
}

test('empty dashboard does not manufacture recommendations and offers history', async () => {
  respond(null);
  render(<DailyPicks />);
  expect(await screen.findByText('等待首次推荐')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('tab',{name:'历史追踪'}));
  expect(await screen.findByText('暂无历史推荐')).toBeInTheDocument();
  expect(window.location.search).toContain('picks=history');
});

test('compact cards show risk and open charts before research or performance', async () => {
  respond(report,[report]);
  render(<DailyPicks />);
  expect(await screen.findByText('测试股票')).toBeInTheDocument();
  expect(screen.getByText('风险')).toBeVisible();
  expect(screen.queryByText('基本面证据')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button',{name:'测试股票 查看K线'}));
  expect(await screen.findByRole('region',{name:'候选行情图'})).toBeInTheDocument();
  expect(window.location.search).toContain('pick=r1-600000.SH');
  fireEvent.click(screen.getByRole('tab',{name:'研究依据'}));
  expect(await screen.findByText('基本面证据')).toBeInTheDocument();
  fireEvent.click(screen.getByText(/风险与来源/));
  expect(screen.getByRole('link',{name:/公司公告/})).toHaveAttribute('href','https://www.sse.com.cn/');
  fireEvent.click(screen.getByRole('tab',{name:'后续表现'}));
  expect(await screen.findByRole('img',{name:'推荐后双口径涨跌曲线'})).toBeInTheDocument();
  expect(screen.getByText('推荐收盘参考价')).toBeInTheDocument();
  expect(screen.getByText('次日开盘参考价')).toBeInTheDocument();
  expect(screen.getByText('未核验触发')).toBeInTheDocument();
});

test('zero picks and blocked research remain distinguishable from no report', async () => {
  respond({...report,status:'blocked',candidates:[],limitations:['行情不齐']});
  render(<DailyPicks />);
  expect(await screen.findByText('本期未推荐标的')).toBeInTheDocument();
  expect(screen.getByText('行情不齐')).toBeInTheDocument();
  expect(screen.getByText('数据受阻')).toBeInTheDocument();
});

test('failed requests show a retry action instead of a false empty result', async () => {
  vi.stubGlobal('fetch',vi.fn(async () => ({ok:false,statusText:'Unavailable',json:async () => ({detail:'账本不可读'})})));
  render(<DailyPicks />);
  expect(await screen.findByRole('alert')).toHaveTextContent('账本不可读');
  expect(screen.getByRole('button',{name:'刷新页面'})).toBeInTheDocument();
  expect(screen.queryByText('等待首次推荐')).not.toBeInTheDocument();
});

test('history supports search, selection persistence and clearing filters',async()=>{
  respond(report,[report]);
  window.history.replaceState({},'','/?picks=history');
  render(<DailyPicks/>);
  expect(await screen.findByRole('table',{name:'历史推荐记录'})).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText('搜索股票或代码'),{target:{value:'600000'}});
  expect(window.location.search).toContain('q=600000');
  await waitFor(()=>expect(screen.getByRole('button',{name:'查看 测试股票'})).not.toBeDisabled());
  fireEvent.click(screen.getByRole('button',{name:'查看 测试股票'}));
  expect(await screen.findByRole('region',{name:'候选行情图'})).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button',{name:'返回历史记录'}));
  expect(await screen.findByLabelText('搜索股票或代码')).toHaveValue('600000');
});
