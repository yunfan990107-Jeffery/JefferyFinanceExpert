import React, { useCallback, useEffect, useRef, useState } from 'react';
import { forkStrategy, getJob, getJobResult, getPlatformData, listJobs, listStrategies } from '../../pages/quant/platformApi';

export const STATUS_LABELS = { frozen_research: '冻结研究版本', research_template: '研究模板', experiment: '未验证实验' };
const MODULE_LABELS = { universe: '股票池', signal: '信号与因子', market: '市场过滤', ranking: '候选排序', portfolio: '仓位与加仓', exit: '卖出规则' };
export const percent = value => value == null || !Number.isFinite(Number(value)) ? '—' : `${(Number(value)*100).toFixed(2)}%`;
export const fixed = (value, n=2) => value == null || !Number.isFinite(Number(value)) ? '—' : Number(value).toFixed(n);
export function normalizedEquity(curve) {
  const base=Number(curve?.[0]?.nav);
  return base>0 ? curve.map(row => Number(row.nav)/base*100) : [];
}

export function usePlatform() {
  const [definitions,setDefinitions]=useState([]), [data,setData]=useState(null), [jobs,setJobs]=useState([]);
  const [error,setError]=useState(''), [generation,setGeneration]=useState(0);
  useEffect(() => {
    let cancelled=false; setError('');
    Promise.all([listStrategies(),getPlatformData(),listJobs()]).then(([defs,status,runs]) => {
      if(cancelled) return;
      if(!Array.isArray(defs)) throw new Error('策略目录格式异常，请确认后端已更新');
      setDefinitions(defs); setData(status); setJobs(Array.isArray(runs)?runs:[]);
    }).catch(e => {if(!cancelled) setError(e.message);});
    return () => {cancelled=true;};
  },[generation]);
  return {definitions,data,jobs,error,reload:() => setGeneration(x => x+1)};
}

export function usePlatformJob() {
  const [run,setRun]=useState(null), [result,setResult]=useState(null), [error,setError]=useState('');
  const generation=useRef(0);
  const select=useCallback(job => {generation.current++; setRun(job); setResult(null); setError('');},[]);
  useEffect(() => {
    if(!run?.run_id) return undefined;
    const token=++generation.current; let timer;
    const poll=async () => {
      try {
        const state=await getJob(run.run_id);
        if(token!==generation.current) return;
        setRun(state);
        if(state.status==='done') {const payload=await getJobResult(run.run_id); if(token===generation.current) setResult(payload);}
        else if(state.status==='failed') setError(state.error || '计算失败');
        else timer=setTimeout(poll,1500);
      } catch(e) {if(token===generation.current) setError(e.message);}
    };
    poll(); return () => {generation.current++; clearTimeout(timer);};
  },[run?.run_id]);
  return {run,result,error,select,setError,busy:run?.status==='queued' || run?.status==='running'};
}

export function PlatformStatus({data,error}) {
  return <div className={`platform-data-status ${data?.status==='ready' && !data?.stale?'':'is-warning'}`}><span>本地数据截至 <strong>{data?.latest_date || '—'}</strong></span><span>{error || data?.message || '正在检查数据…'}</span></div>;
}
export function JobStatus({job,error}) {
  return <>{job && <div className={`quant-run-status is-${job.status}`} role="status"><i /><div><strong>{job.message || job.status}</strong><code>{job.run_id} · {job.phase}</code></div></div>}{error && <p role="alert" className="quant-inline-error">{error}</p>}</>;
}
export function JobHistory({jobs,kind,onSelect}) {
  const rows=jobs.filter(x => x.kind===kind);
  return rows.length ? <label className="platform-history">最近任务<select aria-label="查看历史任务" defaultValue="" onChange={e => {const row=rows.find(x => x.run_id===e.target.value); if(row) onSelect(row);}}><option value="">选择已保存任务…</option>{rows.map(row => <option key={row.run_id} value={row.run_id}>{row.start} · {row.strategy_ids?.join(', ')} · {row.status}</option>)}</select></label> : null;
}
export function StrategyDefinition({definition,onCreated}) {
  const [editing,setEditing]=useState(false), [text,setText]=useState(''), [name,setName]=useState(''), [error,setError]=useState(''), [saving,setSaving]=useState(false);
  useEffect(() => {setEditing(false);setError('');setText(JSON.stringify(definition?.spec,null,2));setName('');},[definition?.id]);
  if(!definition) return null;
  const save=async () => {setSaving(true);setError('');try {const child=await forkStrategy(definition.id,{name,spec:JSON.parse(text)});setEditing(false);onCreated?.(child);} catch(e) {setError(e.message);} finally {setSaving(false);}};
  return <section className="quant-card card platform-definition"><div className="quant-section-heading"><div><span>STRATEGY DEFINITION</span><h3>{definition.name}</h3></div><span className="quant-neutral-badge">{STATUS_LABELS[definition.status]}</span></div><p>{definition.description}</p><dl>{Object.entries(definition.modules || {}).map(([key,value]) => <div key={key}><dt>{MODULE_LABELS[key] || key}</dt><dd>{typeof value==='string'?value:JSON.stringify(value)}</dd></div>)}</dl><small>版本 {definition.version} · 身份 {definition.definition_hash?.slice(0,16)} · 排序分不是上涨概率</small>{definition.plugin==='declarative' && <button type="button" className="platform-secondary" onClick={() => setEditing(x => !x)}>派生实验版本</button>}{editing && <div className="platform-editor"><p>仅接受已注册因子与条件树。另存独立实验，不执行 Python。</p><label>实验名称<input aria-label="实验名称" value={name} onChange={e => setName(e.target.value)} /></label><label>策略 JSON<textarea aria-label="策略 JSON" value={text} onChange={e => setText(e.target.value)} rows={18} spellCheck={false} /></label><button type="button" className="quant-primary-button" disabled={saving || !name.trim()} onClick={save}>{saving?'校验并保存…':'保存实验版本'}</button></div>}{error && <p role="alert" className="quant-inline-error">{error}</p>}</section>;
}
