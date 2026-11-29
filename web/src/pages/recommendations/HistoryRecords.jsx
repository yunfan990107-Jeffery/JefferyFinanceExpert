import React, { useEffect, useState } from 'react';
import { apiRequest } from '../../api';
import { pct, tone, updatePickLocation } from './location';

export default function HistoryRecords({ location, onOpen, refreshKey }) {
  const [data,setData] = useState(null), [error,setError] = useState(''), [busy,setBusy] = useState(false);
  const {q,start,end,asset,status,offset} = location;
  useEffect(() => {
    const controller = new AbortController();setBusy(true);setError('');
    const timer = setTimeout(async () => {
      const p = new URLSearchParams({limit:'20',offset:String(offset)});
      Object.entries({q,start,end,asset_type:asset,status}).forEach(([key,value]) => { if(value) p.set(key,value); });
      try {
        const result = await apiRequest(`/api/daily-picks/records?${p}`,{signal:controller.signal});
        if(!controller.signal.aborted) setData(result);
      } catch(err) { if(!controller.signal.aborted) setError(err.message); }
      finally { if(!controller.signal.aborted) setBusy(false); }
    },q ? 250 : 0);
    return () => { clearTimeout(timer);controller.abort(); };
  },[q,start,end,asset,status,offset,refreshKey]);
  const filter = patch => updatePickLocation({...patch,offset:null},true);
  const hasFilters = Boolean(q || start || end || asset || status);
  return <section className="picks-history" aria-label="推荐记录查询">
    <div className="card picks-filter-card"><div className="picks-filter-top">
      <label className="picks-search">搜索股票或代码<input type="search" value={q} placeholder="名称或代码，例如 600000" onChange={e=>filter({q:e.target.value})}/></label>
      <label>标的类型<select value={asset} onChange={e=>filter({asset:e.target.value})}><option value="">全部类型</option><option value="stock">主板股票</option><option value="etf">ETF</option></select></label>
      <label>发布结果<select value={status} onChange={e=>filter({decision:e.target.value})}><option value="">全部结果</option><option value="complete">研究完成</option><option value="blocked">数据受阻</option></select></label>
    </div><details className="picks-date-filter" open={Boolean(start || end)}><summary>按推荐日期筛选</summary><div>
      <label>开始日期<input type="date" value={start} onChange={e=>filter({from:e.target.value})}/></label>
      <label>结束日期<input type="date" value={end} min={start} onChange={e=>filter({to:e.target.value})}/></label>
    </div></details><div className="picks-filter-foot"><span>{busy ? '正在查找…' : data ? `共 ${data.total} 条记录` : '按名称、代码或日期查找历史判断'}</span>
      {hasFilters && <button type="button" className="picks-link-button" onClick={()=>filter({q:null,from:null,to:null,asset:null,decision:null})}>清空筛选</button>}</div></div>
    {error && <p className="card picks-warning" role="alert">历史读取失败：{error}</p>}
    {!error && !data && <p role="status">正在读取历史推荐…</p>}
    {!error && data && !data.items.length && <div className="card picks-empty"><h3>{hasFilters ? '没有符合筛选条件的记录' : '暂无历史推荐'}</h3>
      <p>{hasFilters ? '尝试缩短股票名称、调整日期，或清空筛选。' : '首份正式推荐发布后，将在这里持续跟踪。'}</p></div>}
    {data?.items.length>0 && <div className={`card picks-record-list ${busy?'is-loading':''}`} aria-busy={busy}>
      <div className="picks-table-wrap"><table aria-label="历史推荐记录"><thead><tr><th>推荐日</th><th>标的</th><th>跟踪状态</th><th>次日开盘后涨跌</th><th>5／10／20日</th><th>查看</th></tr></thead>
        <tbody>{data.items.map(row=>{
          const metric=row.performance?.next_open;
          return <tr key={row.id}><td data-label="推荐日">{row.report_date}<small>修订 {row.revision}</small></td>
            <td data-label="标的"><strong>{row.name}</strong><small>{row.ts_code || '空推荐亦留档'}</small></td>
            <td data-label="状态">{row.status==='blocked'?'数据受阻':!row.ts_code?'无合适标的':metric?.latest_return==null?'等待行情':'价格跟踪中'}</td>
            <td data-label="次日开盘后涨跌" className={tone(metric?.latest_return)}>{pct(metric?.latest_return)}</td>
            <td data-label="5／10／20日">{['5','10','20'].map(n=>pct(metric?.horizons?.[n])).join(' / ')}</td>
            <td><button type="button" className="picks-link-button" aria-label={`查看 ${row.name}`} onClick={()=>onOpen(row)} disabled={busy}>查看详情 →</button></td></tr>;
        })}</tbody></table></div>
      <div className="picks-pagination"><span>每个推荐日按最新修订展示，详情保留原始版本。价格表现不代表成交。</span><div>
        <button type="button" disabled={busy || offset===0} onClick={()=>updatePickLocation({offset:Math.max(0,offset-20)},true)}>上一页</button>
        <button type="button" disabled={busy || !data.has_more} onClick={()=>updatePickLocation({offset:offset+20},true)}>下一页</button>
      </div></div></div>}
  </section>;
}
