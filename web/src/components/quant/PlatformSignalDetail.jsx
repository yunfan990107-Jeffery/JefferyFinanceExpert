import React, { useEffect, useRef, useState } from 'react';
import KlineChart from '../KlineChart';
import BrickChart from '../research/BrickChart';
import { getCandidateChart } from '../../pages/quant/platformApi';
import { fixed } from './PlatformShared';
import '../screen/screen.css';

const PERIODS=[5,20,60];
const LABELS={raw_hit:'双上五信号',cash_hit:'现金流与行业估值门槛',technical_score:'双上五技术分',factor_score:'同行业账面收益率百分位',entry_hit:'最终入选',rank_score:'策略排序分',above_ma20_ratio:'市场站上MA20比例',above_ma20_ratio_lag5:'五交易日前站上MA20比例',above_ma60_ratio:'市场站上MA60比例',advancer_ratio:'市场上涨股票比例',breadth_rebound_hit:'低位宽度回升',low_breadth_hit:'低宽度条件',d17_market_day:'A类市场环境',strong_only_day:'仅强扩散路径',close:'原始收盘价',pre_close:'原始前收盘价',change_pct:'当日涨跌幅（%）',is_entry_eligible:'股票池买入资格',is_tradable:'当日可交易'};
export default function PlatformSignalDetail({row,runId,onClose}) {
  const [chart,setChart]=useState(null),[error,setError]=useState(''),[mode,setMode]=useState('ma'),[range,setRange]=useState(null);
  const closeRef=useRef(null),onCloseRef=useRef(onClose);
  onCloseRef.current=onClose;
  useEffect(() => {
    let alive=true;const overflow=document.body.style.overflow;document.body.style.overflow='hidden';closeRef.current?.focus();
    const key=e => {if(e.key==='Escape') onCloseRef.current();};document.addEventListener('keydown',key);
    getCandidateChart(runId,row.ts_code).then(x => {if(alive) setChart(x);}).catch(e => {if(alive) setError(e.message);});
    return () => {alive=false;document.body.style.overflow=overflow;document.removeEventListener('keydown',key);};
  },[runId,row.ts_code]);
  const fields=Object.entries(row).filter(([k]) => !['ts_code','name','trade_date','rank'].includes(k));
  return <div className="signal-modal-overlay" onMouseDown={e => {if(e.target===e.currentTarget) onClose();}}><section className="signal-modal" role="dialog" aria-modal="true" aria-label="策略信号详情">
    <header className="signal-modal__header"><div><h2>{row.name || row.ts_code}</h2><p>{row.ts_code} · 原始排名 #{row.rank} · 排序分 {fixed(row.rank_score,4)}</p></div><button ref={closeRef} className="signal-modal__close" onClick={onClose} aria-label="关闭详情">×</button></header>
    <div className="signal-modal__body"><p className="platform-note">来自本次运行的行情快照，不读取旧选股数据库。连续价格按信号日收盘价归一展示，原始价格用于成交；不改变筛选指标。排序分不等于胜率。</p>
      {error && <p role="alert" className="quant-inline-error">{error}</p>}
      {!chart && !error && <p role="status">正在加载快照图表…</p>}
      {chart && <><div className="signal-chart-controls"><div className="signal-chart-controls__group"><button className={mode==='ma'?'is-active':''} onClick={() => setMode('ma')}>MA5/20/60</button><button className={mode==='zg'?'is-active':''} onClick={() => setMode('zg')}>黄白线</button></div></div><KlineChart data={chart.kline} zgSeries={chart.zg?.chart} maMode={mode} maPeriods={PERIODS} height={480} subIndicator="kdj" onVisibleRangeChange={setRange} /><BrickChart data={chart.zg?.chart?.brick || []} visibleRange={range} height={110} /></>}
      <h3>入选事实与原始因子</h3><div className="quant-stock-table-wrap"><table className="quant-stock-table"><thead><tr><th>字段</th><th>数值 / 状态</th></tr></thead><tbody>{fields.map(([key,value]) => <tr key={key}><td>{LABELS[key] || key}</td><td>{typeof value==='boolean'?(value?'是':'否'):typeof value==='number'?fixed(value,4):String(value ?? '缺失')}</td></tr>)}</tbody></table></div>
    </div>
  </section></div>;
}
