import React, { useEffect, useId, useRef, useState } from 'react';
import { apiRequest } from '../../api';

export const ENDPOINT = '/api/long-term';
export const KINDS = {salary:'工资投入',bonus:'奖金投入',other:'其他入金',withdrawal:'出金'};
export const money = value => value == null ? '—' : '¥'+Number(value).toLocaleString('zh-CN',{maximumFractionDigits:2});
export const pct = value => value == null ? '—' : Number(value).toFixed(2)+'%';
const request = (url, body) => apiRequest(ENDPOINT+url,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});

export function InvestmentEditor({ editor, data, close, saved }) {
  const dialog = useRef(null);
  const titleId = useId();
  const editing = editor.record;
  const [day,setDay] = useState(editing?.date || data.today);
  const [values,setValues] = useState(editing?.values || data.snapshots.at(-1)?.values || {});
  const [reserve,setReserve] = useState(editing?.reserve ?? data.snapshots.at(-1)?.reserve ?? '');
  const [kind,setKind] = useState(editing?.kind || editor.reminder?.kind || 'salary');
  const [amount,setAmount] = useState(editing?.amount ?? editor.reminder?.remaining ?? '');
  const [period,setPeriod] = useState(editing?.period || editor.reminder?.period || '');
  const [note,setNote] = useState(editing?.note || '');
  const [planFunding,setPlanFunding] = useState(false);
  const [settings,setSettings] = useState(data.settings);
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState('');
  const [key] = useState(() => editing?.id || globalThis.crypto?.randomUUID?.() || Date.now().toString(36));
  useEffect(() => {
    const element = dialog.current;
    const previous = document.activeElement;
    if (element.showModal) element.showModal();
    else element.setAttribute('open','');
    return () => {
      if (element.open && element.close) element.close();
      previous?.focus();
    };
  }, []);

  const snapshot = editor.type==='snapshot';
  const cashflow = editor.type==='flow';
  const isContribution = kind==='salary' || kind==='bonus';
  const submit = async event => {
    event.preventDefault();
    setError('');
    setBusy(true);
    try {
      if (snapshot) {
        await request('/snapshots/'+day, {values,reserve:reserve || 0,note});
      } else if (cashflow) {
        await request('/flows/'+key,{date:day,kind,amount,period:period || null,note,
          ...(isContribution && planFunding && {available_for_planning:true})});
      } else {
        await request('/settings',Object.fromEntries(Object.entries(settings).map(([k,v])=>[k,Number(v)])));
      }
    } catch (failure) {
      setError(failure.message);
      setBusy(false);
      return;
    }
    await saved();
  };
  const change = (key,value) => setSettings({...settings,[key]:value});
  return <dialog className="lt-dialog" ref={dialog} aria-labelledby={titleId}
    onCancel={event => {event.preventDefault(); if (!busy) close();}}>
    <form onSubmit={submit}>
      <div className="lt-dialog-head"><div><span className="lt-kicker">LONG-TERM LEDGER</span>
        <h2 id={titleId}>{snapshot ? '记录持仓快照' : cashflow ? '登记资金流水' : '设置投入计划'}</h2></div>
        <button type="button" className="lt-icon-btn" aria-label="关闭" disabled={busy} onClick={close}>×</button></div>
      {snapshot && <>
        <p className="lt-helper">请填同一天的人民币估值。确认没有持仓的类别请填 0。当天已到账资金应计入快照，同日保存会覆盖原记录。</p>
        <label className="lt-field">估值日期<input type="date" required min="1900-01-01" max={data.today} value={day} onChange={e=>setDay(e.target.value)}/></label>
        <div className="lt-field-grid">{data.assets.map(asset =>
          <label className="lt-field" key={asset.id}>{asset.label}
            <input inputMode="decimal" type="number" min="0" step=".01" required value={values[asset.id] ?? ''} placeholder="请输入金额"
              onChange={e=>setValues({...values,[asset.id]:e.target.value})}/></label>)}
          <label className="lt-field">独立应急金<input type="number" min="0" step=".01" value={reserve} placeholder="0 元" onChange={e=>setReserve(e.target.value)}/></label>
        </div>
      </>}
      {cashflow && <>
        <p className="lt-helper">记录实际进出组合的资金。组合内部买卖、换汇和分红均体现在持仓快照中。</p>
        <div className="lt-field-grid">
          <label className="lt-field">到账日期<input type="date" required min="1900-01-01" max={data.today} value={day} onChange={e=>setDay(e.target.value)}/></label>
          <label className="lt-field">资金类型<select value={kind} onChange={e=>{setKind(e.target.value);setPlanFunding(false);}}>
            {Object.entries(KINDS).map(([id,label])=><option key={id} value={id}>{label}</option>)}</select></label>
          <label className="lt-field">金额（元）<input type="number" required min=".01" step=".01" value={amount} onChange={e=>setAmount(e.target.value)}/></label>
          {isContribution && <label className="lt-field">对应计划月份<input type="month" value={period} onChange={e=>setPeriod(e.target.value)}/></label>}
        </div>
        {isContribution && <label className="lt-preview-assumption"><input type="checkbox" checked={planFunding}
          onChange={e=>setPlanFunding(e.target.checked)}/>这笔钱仍可用于投资，纳入管家分配</label>}
      </>}
      {!snapshot && !cashflow && <>
        <p className="lt-helper">日期设为 31 表示月末。计划金额可随实际收入调整，页面按已登记的流水核对完成度。</p>
        <div className="lt-field-grid">
          {[
            ['salary_amount','每月工资投入（元）',0,null,'.01'],['salary_day','工资计划日',1,31,'1'],
            ['bonus_amount','年度奖金投入（元）',0,null,'.01'],['bonus_month','奖金月份',1,12,'1'],['bonus_day','奖金计划日',1,31,'1'],
          ].map(([id,label,min,max,step]) => <label className="lt-field" key={id}>{label}
            <input type="number" required min={min} max={max ?? undefined} step={step} value={settings[id]} onChange={e=>change(id,e.target.value)}/></label>)}
        </div>
      </>}
      {(snapshot || cashflow) && <label className="lt-field">备注（选填）<input maxLength={240} value={note} onChange={e=>setNote(e.target.value)}/></label>}
      {error && <div className="lt-warning" role="alert">{error}</div>}
      <div className="lt-dialog-actions"><button type="button" className="lt-btn lt-secondary" disabled={busy} onClick={close}>取消</button>
        <button type="submit" className="lt-btn" disabled={busy}>{busy ? '保存中…' : snapshot ? '保存快照' : cashflow ? '保存流水' : '保存计划'}</button></div>
    </form>
  </dialog>;
}

export function useLedgerRemoval(refresh) {
  const [confirm,setConfirm] = useState(null);
  const [error,setError] = useState('');
  const [busy,setBusy] = useState(false);
  const remove = async () => {
    setBusy(true);
    setError('');
    try {
      await apiRequest(ENDPOINT+confirm.path,{method:'DELETE'});
      setConfirm(null);
      await refresh();
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  };
  const feedback = <>
    {error && <div className="lt-warning" role="alert">{error}</div>}
    {confirm && <div className="lt-warning lt-confirm" role="alert">
      <span>删除 {confirm.label}？收益与计划完成度会重新计算。</span>
      <button className="lt-link" disabled={busy} onClick={()=>setConfirm(null)}>取消</button>
      <button className="lt-link" disabled={busy} onClick={remove}>确认删除</button></div>}
  </>;
  return {feedback,setConfirm};
}

export function SnapshotHistory({data, open, refresh}) {
  const {feedback,setConfirm} = useLedgerRemoval(refresh);
  return <details className="lt-card lt-execution-check lt-snapshot-history">
    <summary>历史估值快照（{data.snapshots.length} 份）</summary>
    {feedback}
    {data.snapshots.length===0 ? <p className="lt-empty">首份同日完整快照待建立。上方仍可查看已录入的持仓。</p> : <div className="lt-table-wrap"><table className="lt-table">
      <thead><tr><th>估值日</th><th>组合市值</th><th>应急金</th><th>备注</th><th>操作</th></tr></thead>
      <tbody>{[...data.snapshots].reverse().map(item=><tr key={item.date}><td>{item.date}</td><td>{money(item.value)}</td>
        <td>{money(item.reserve)}</td><td>{item.note || '—'}</td><td className="lt-row-actions">
          <button className="lt-link" onClick={()=>open({type:'snapshot',record:item})}>编辑</button>
          <button className="lt-link" onClick={()=>setConfirm({path:'/snapshots/'+item.date,label:item.date+' 快照'})}>删除</button>
        </td></tr>)}</tbody>
    </table></div>}
  </details>;
}
