import React, { useEffect, useState } from 'react';
import { apiRequest } from '../../api';
import PerformanceChart from './PerformanceChart';
import {pct,tone} from './location';

export default function PerformancePanel({ pick, refreshKey }) {
  const [data,setData]=useState(null),[error,setError]=useState(''),[range,setRange]=useState('all'),[compare,setCompare]=useState(true);
  useEffect(()=>{
    const controller=new AbortController();setData(null);setError('');
    apiRequest(`/api/daily-picks/recommendations/${encodeURIComponent(pick.id)}/performance`,{signal:controller.signal})
      .then(result=>{if(!controller.signal.aborted)setData(result);}).catch(err=>{if(!controller.signal.aborted)setError(err.message);});
    return()=>controller.abort();
  },[pick.id,refreshKey]);
  const shown=data?{...data,curve:range==='all'?data.curve:data.curve.slice(-Number(range))}:null;
  const horizon=(metric,n)=>metric.horizons[n]!=null?pct(metric.horizons[n]):metric.horizon_status?.[n]==='not_due'?'未到期':metric.horizon_status?.[n]==='missing_data'?'缺行情':'待数据';
  return <section className="card picks-performance" aria-label="推荐表现"><header><div><span className="picks-eyebrow">发布后的价格观察 · 非实盘收益</span><h3>{pick.name} · 后续表现</h3></div>
    <span className="picks-badge">{data?.trigger_status||'未核验触发'}</span></header>
    {error&&<p role="alert" className="picks-warning">曲线读取失败：{error}</p>}{!data&&!error&&<p role="status">正在读取跟踪行情…</p>}
    {data&&<><div className="picks-performance-overview"><div><span>次日开盘后累计涨跌</span><strong className={tone(data.next_open.latest_return)}>{pct(data.next_open.latest_return)}</strong>
      <small>区间最大回撤 {pct(data.next_open.max_drawdown==null?null:-data.next_open.max_drawdown)}</small></div>
      <div className="picks-base-explanation"><span>次日开盘参考价</span><b>{data.next_open.baseline_price==null?'等待行情':`¥${data.next_open.baseline_price.toFixed(3)}`}</b><small>{data.next_open.baseline_date||'尚未取得下一交易日行情'}</small>
        <span>推荐收盘参考价</span><b>¥{data.reference.baseline_price.toFixed(3)}</b><small>{data.reference.baseline_date} · 参考口径 {pct(data.reference.latest_return)}</small></div></div>
      <div className="picks-curve-controls"><div aria-label="跟踪曲线范围">{[['5','近5日'],['10','近10日'],['20','近20日'],['all','全部']].map(([id,label])=><button type="button" key={id} aria-pressed={range===id} onClick={()=>setRange(id)}>{label}</button>)}</div>
        <label><input type="checkbox" checked={compare} onChange={e=>setCompare(e.target.checked)}/>对比推荐收盘价</label></div>
      {shown.curve.length?<PerformanceChart data={shown} showReference={compare}/>:<p className="picks-muted">尚无可展示的价格记录。</p>}
      <p className="picks-muted">主线从发布后的下一交易日开盘价起算；副线以推荐日收盘价为参考，差异包含隔夜跳空。两者均不表示实际成交。</p>
      <div className="picks-table-wrap" tabIndex={0}><table aria-label="分阶段涨跌幅"><thead><tr><th>观察口径</th><th>5 交易日</th><th>10 交易日</th><th>20 交易日</th></tr></thead>
        <tbody>{[['次日开盘价',data.next_open],['收盘参考价',data.reference]].map(([label,metric])=><tr key={label}><th scope="row">{label}</th>{['5','10','20'].map(n=><td key={n} className={tone(metric.horizons[n])}>{horizon(metric,n)}</td>)}</tr>)}</tbody></table></div>
      <p className="picks-muted">阶段表现按发布之后第 5／10／20 个交易日计数；上方范围按钮仅改变曲线显示范围。</p>
      {data.warnings.length>0&&<ul className="picks-warning">{data.warnings.map((note,i)=><li key={i}>{note}</li>)}</ul>}
      <details className="picks-evidence"><summary>完整数据与计算口径 · 行情截至 {data.data_through||'尚无'}</summary><p>{data.basis}</p>
        <div className="picks-table-wrap"><table aria-label="每日观察数据"><thead><tr><th>交易日</th><th>收盘参考口径</th><th>次日开盘口径</th></tr></thead>
          <tbody>{data.curve.map(row=><tr key={row.day}><th scope="row">{row.day}</th><td>{pct(row.reference_return)}</td><td>{pct(row.next_open_return)}</td></tr>)}</tbody></table></div></details>
    </>}
  </section>;
}
