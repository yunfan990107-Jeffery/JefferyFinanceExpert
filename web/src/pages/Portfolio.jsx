import React, { useState, useEffect, useRef } from 'react';
import Chart from 'chart.js/auto';
import ChartDataLabels from 'chartjs-plugin-datalabels';
import { apiFetch } from '../api';
import Stat from '../components/Stat';
import Tag from '../components/Tag';


const inputStyle = { background: 'var(--surface-solid)', border: '1px solid var(--border-strong)', color: 'var(--text)', padding: '10px 13px', borderRadius: 5, fontSize: 15, flex: 1 };
const defaultTypes = ['股票', '基金', '债券', '黄金', '现金及存款'];

export default function Portfolio() {
  const [data, setData] = useState(null);
  const [adjust, setAdjust] = useState(null);
  const [typeFilter, setTypeFilter] = useState('全部');
  const [tagPool, setTagPool] = useState({});
  const [curveData, setCurveData] = useState([]);
  const [showTagEdit, setShowTagEdit] = useState(false);
  const [searchQ, setSearchQ] = useState('');
  const [suggestions, setSuggestions] = useState([]);
  const [formCode, setFormCode] = useState('');
  const [formName, setFormName] = useState('');
  const [formCost, setFormCost] = useState('');
  const [formType, setFormType] = useState('');
  const curveRef = useRef(null);
  const curveChartRef = useRef(null);
  const donutRefs = { L1: useRef(null), L2: useRef(null), L3: useRef(null), L4: useRef(null) };
  const donutCharts = useRef({});

  const load = async () => {
    const r = await apiFetch('/api/portfolio'); if (r) setData(r);
    const t = await apiFetch('/api/portfolio/tags'); if (t) setTagPool(t);
  };
  useEffect(() => { load(); }, []);

  // Curve data
  useEffect(() => {
    apiFetch('/api/portfolio/curve?type=全部&days=90').then(d => d && setCurveData(d));
  }, [data]);

  // Curve chart
  useEffect(() => {
    if (!curveRef.current || !curveData.length) return;
    if (curveChartRef.current) curveChartRef.current.destroy();
    const ctx = curveRef.current.getContext('2d');
    const labels = curveData.map(d => d.date.substring(5));
    const values = curveData.map(d => d.value / 10000);
    curveChartRef.current = new Chart(ctx, {
      type: 'line',
      data: {
        labels,
        datasets: [{ data: values, borderColor: '#2563EB', backgroundColor: 'rgba(37,99,235,0.04)', fill: true, tension: 0.3, pointRadius: 0, borderWidth: 1.5 }],
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        interaction: { mode: 'index', intersect: false },
        plugins: { legend: { display: false }, tooltip: { callbacks: { label: ctx => '¥' + ctx.raw.toFixed(1) + '万' } }, datalabels: { display: false } },
        scales: {
          x: { display: true, ticks: { font: { size: 9, family: 'Fira Code' }, color: '#94A3B8', maxTicksLimit: 8, callback: (v, i) => i % Math.ceil(labels.length / 6) === 0 ? labels[i] : '' } },
          y: { grid: { color: 'rgba(0,0,0,0.04)' }, ticks: { font: { size: 10, family: 'Fira Code' }, color: '#94A3B8', callback: v => v + 'w', maxTicksLimit: 4 } },
        },
      },
    });
    return () => { if (curveChartRef.current) { curveChartRef.current.destroy(); curveChartRef.current = null; } };
  }, [curveData]);

  // 4-level donut charts
  useEffect(() => {
    if (!data?.positions?.length) return;
    const levels = {
      L1: { key: 'type', label: 'L1 大类', colors: { '股票':'#2563EB','基金':'#3B82F6','黄金':'#D97706','债券':'#059669','现金及存款':'#64748B' } },
      L2: { key: 'category', label: 'L2 地域', colors: { '境内':'#3B82F6','境外':'#F59E0B' } },
      L3: { key: 'tag2', label: 'L3 策略', colors: { '成长':'#EF4444','价值':'#3B82F6','红利':'#059669','平衡':'#8B5CF6' } },
      L4: { key: 'tag3', label: 'L4 行业', colors: { '半导体':'#3B82F6','白酒':'#EF4444','新能源':'#10B981','AI':'#8B5CF6','医药':'#EC4899','消费':'#F59E0B' } },
    };
    Object.entries(levels).forEach(([lv, cfg]) => {
      const canvas = donutRefs[lv]?.current;
      if (!canvas) return;
      if (donutCharts.current[lv]) donutCharts.current[lv].destroy();
      const agg = {};
      data.positions.forEach(p => { const k = p[cfg.key] || '其他'; agg[k] = (agg[k] || 0) + (p.market_value || 0); });
      const total = Object.values(agg).reduce((a, b) => a + b, 0);
      const palette = ['#2563EB','#3B82F6','#F59E0B','#10B981','#EF4444','#8B5CF6','#EC4899','#64748B'];
      donutCharts.current[lv] = new Chart(canvas.getContext('2d'), {
        type: 'doughnut',
        data: {
          labels: Object.keys(agg),
          datasets: [{ data: Object.values(agg), backgroundColor: Object.keys(agg).map((k, i) => cfg.colors[k] || palette[i % palette.length]), borderWidth: 1, borderColor: '#fff' }],
        },
        options: {
          responsive: true, maintainAspectRatio: true, cutout: '55%',
          plugins: {
            legend: { display: false },
            tooltip: { callbacks: { label: ctx => `${ctx.label}: ${(ctx.raw/total*100).toFixed(1)}% (¥${(ctx.raw/10000).toFixed(1)}万)` } },
            datalabels: {
              color: '#fff',
              font: { size: 10, weight: 'bold' },
              formatter: (value, ctx) => {
                const pct = (value / total * 100);
                return pct > 5 ? pct.toFixed(1) + '%' : '';
              },
            },
          },
        },
      });
    });
    return () => { Object.values(donutCharts.current).forEach(c => c?.destroy()); };
  }, [data]);

  const doAdd = async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    await apiFetch('/api/portfolio/add', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        code: formCode || f.get('code'), name: formName || f.get('name'), type: formType || f.get('type'),
        category: f.get('cat'), tag2: f.get('tag2'), tag3: f.get('tag3'),
        cost: parseFloat(formCost || f.get('cost')), quantity: parseFloat(f.get('qty')),
      }),
    });
    setSearchQ(''); setFormCode(''); setFormName(''); setFormCost(''); setFormType('');
    load(); e.target.reset();
  };

  const doAdjust = async () => {
    if (!adjust) return;
    await apiFetch('/api/portfolio/adjust/' + adjust.id, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: adjust.action, quantity: adjust.quantity, price: adjust.price }),
    });
    setAdjust(null); load();
  };

  const doDelete = async (id) => { if (!confirm('确认删除？')) return; await apiFetch('/api/portfolio/' + id, { method: 'DELETE' }); load(); };

  // Search
  const doSearch = async (q) => {
    if (!q || q.length < 1) { setSuggestions([]); return; }
    const r = await apiFetch('/api/stock/search?q=' + encodeURIComponent(q));
    if (r?.length) {
      const enriched = await Promise.all(r.slice(0, 5).map(async s => {
        const info = await apiFetch('/api/stock/info/' + s.code);
        return { code: (s.code || '').replace(/^(sh|sz|bj)/, ''), name: s.name, close: info?.close || 0, type: info?.type || '股票' };
      }));
      setSuggestions(enriched);
    } else setSuggestions([]);
  };

  const selectStock = (s) => { setFormCode(s.code); setFormName(s.name); setFormCost(s.close ? s.close.toFixed(2) : ''); setFormType(s.type); setSearchQ(s.code + ' ' + s.name); setSuggestions([]); };

  // Tag management
  const saveTags = async () => { await apiFetch('/api/portfolio/tags', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(tagPool) }); load(); };
  const addTag = (lv) => { setTagPool(p => { const n = { L2: [...(p.L2 || [])], L3: [...(p.L3 || [])], L4: [...(p.L4 || [])] }; n[lv].push(''); return n; }); };
  const delTag = (lv, i) => { setTagPool(p => { const n = { L2: [...(p.L2 || [])], L3: [...(p.L3 || [])], L4: [...(p.L4 || [])] }; n[lv].splice(i, 1); return n; }); };

  if (!data) return <div style={{ padding: 40, color: 'var(--muted)' }}>加载中…</div>;

  const s = data.summary || {};
  const positions = data.positions || [];
  const allTypes = [...defaultTypes];
  positions.forEach(p => { if (!allTypes.includes(p.type)) allTypes.push(p.type); });
  const types = ['全部', ...allTypes];
  const filtered = typeFilter === '全部' ? positions : positions.filter(p => p.type === typeFilter);

  const renderRow = (p) => (
    <tr key={p.id}>
      <td style={{ padding: '6px 10px' }}>
        <Tag category={p.type} />
        {(p.category || p.tag2 || p.tag3) ? <span style={{ fontSize: 10, color: 'var(--muted)', marginLeft: 4 }}>{[p.category, p.tag2, p.tag3].filter(x => x).join(' · ')}</span> : null}
      </td>
      <td style={{ padding: '6px 10px' }}>
        <span style={{ color: 'var(--primary)', fontFamily: 'var(--font-mono)', fontSize: 15 }}>{p.code || p.name}</span>
        {p.code && <span style={{ fontSize: 14, color: 'var(--text)' }}> {p.name}</span>}
      </td>
      <td style={{ padding: '6px 10px', fontFamily: 'var(--font-mono)', fontSize: 14, color: 'var(--text-secondary)' }}>{p.cost ? p.cost.toFixed(2) : '—'}</td>
      <td style={{ padding: '6px 10px', fontFamily: 'var(--font-mono)', fontSize: 14 }}>{p.quantity}{p.unit}</td>
      <td style={{ padding: '6px 10px', fontFamily: 'var(--font-mono)', fontSize: 14 }}>{p.close ? p.close.toFixed(2) : '—'}</td>
      <td style={{ padding: '6px 10px', fontFamily: 'var(--font-mono)', fontSize: 14 }}>{(p.market_value || 0).toLocaleString()}</td>
      <td style={{ padding: '6px 10px', fontFamily: 'var(--font-mono)', fontSize: 14, color: p.pnl_pct >= 0 ? 'var(--up)' : 'var(--down)', fontWeight: 600 }}>
        {(p.pnl_pct >= 0 ? '+' : '') + (p.pnl_pct || 0).toFixed(1)}%
      </td>
      <td style={{ padding: '6px 10px', fontFamily: 'var(--font-mono)', fontSize: 12, color: p.day_change >= 0 ? 'var(--up)' : 'var(--down)' }}>
        {(p.day_change >= 0 ? '+' : '') + (p.day_change || 0).toFixed(2)}%
      </td>
      <td style={{ padding: '6px 10px', whiteSpace: 'nowrap' }}>
        <button onClick={() => setAdjust({ id: p.id, name: p.name, action: 'buy', quantity: 0, price: 0 })}
          style={{ border: 'none', background: 'var(--primary)', color: '#fff', borderRadius: 3, marginRight: 4, padding: '3px 8px', fontSize: 12, cursor: 'pointer' }}>+</button>
        <button onClick={() => setAdjust({ id: p.id, name: p.name, action: 'sell', quantity: 0, price: 0 })}
          style={{ border: '1px solid rgba(220,38,38,0.3)', color: 'var(--down)', background: 'transparent', borderRadius: 3, marginRight: 4, padding: '3px 8px', fontSize: 12, cursor: 'pointer' }}>-</button>
        <button onClick={() => doDelete(p.id)} style={{ border: 'none', background: 'transparent', color: '#94A3B8', cursor: 'pointer', fontSize: 16, padding: '0 2px' }}>×</button>
      </td>
    </tr>
  );

  return (
    <div>
      {/* ── Row 1: 收益概览 + 分布图 ── */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 14, marginBottom: 14 }}>
        {/* 收益概览 + 曲线 */}
        <div className="card">
          <div className="card-title">收益概览</div>
          <div style={{ display: 'flex', gap: 28, marginBottom: 12 }}>
            <Stat label="累计收益率" val={(s.total_pnl_pct || 0).toFixed(2) + '%'} color={s.total_pnl_pct >= 0 ? 'var(--up)' : 'var(--down)'} />
            <Stat label="总市值" val={'¥' + ((s.total_value || 0) / 10000).toFixed(1) + '万'} />
            <Stat label="总成本" val={'¥' + ((s.total_cost || 0) / 10000).toFixed(1) + '万'} />
            <Stat label="累计盈亏" val={(s.total_pnl >= 0 ? '+' : '') + '¥' + Math.abs(s.total_pnl || 0).toLocaleString()} color={s.total_pnl >= 0 ? 'var(--up)' : 'var(--down)'} />
          </div>
          <div style={{ height: 180 }}><canvas ref={curveRef} /></div>
        </div>

        {/* 持仓分布 — 4级标签 */}
        <div className="card">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <div className="card-title" style={{ margin: 0 }}>持仓分布</div>
            <button onClick={() => setShowTagEdit(!showTagEdit)} style={{ border: '1px solid var(--border)', background: 'transparent', color: 'var(--muted)', fontSize: 11, padding: '3px 10px', borderRadius: 4, cursor: 'pointer' }}>
              {showTagEdit ? '收起' : '管理标签'}
            </button>
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
            {[
              ['L1', 'L1 大类'],
              ['L2', 'L2 地域'],
              ['L3', 'L3 策略'],
              ['L4', 'L4 行业'],
            ].map(([lv, label]) => (
              <div key={lv} style={{ textAlign: 'center' }}>
                <div style={{ fontSize: 11, color: 'var(--muted)', marginBottom: 4 }}>{label}</div>
                <div style={{ width: 130, height: 130, margin: '0 auto' }}><canvas ref={donutRefs[lv]} /></div>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* ── Tag edit popover ── */}
      {showTagEdit && (
        <div className="card" style={{ marginBottom: 14, padding: 14 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <span style={{ fontSize: 14, fontWeight: 600 }}>标签管理</span>
            <button onClick={saveTags} style={{ background: 'var(--primary)', color: '#fff', border: 'none', padding: '4px 12px', borderRadius: 4, fontSize: 12, cursor: 'pointer' }}>保存</button>
          </div>
          <div style={{ display: 'flex', gap: 16 }}>
            {[
              ['L2', '地域', (tagPool.L2 || [])],
              ['L3', '策略', (tagPool.L3 || [])],
              ['L4', '行业', (tagPool.L4 || [])],
            ].map(([key, label, tags]) => (
              <div key={key} style={{ flex: 1 }}>
                <div style={{ fontSize: 10, color: 'var(--muted)', marginBottom: 4, textTransform: 'uppercase', letterSpacing: 0.5 }}>{label}</div>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                  {tags.map((t, i) => (
                    <span key={i} className="tag tag-default" style={{ display: 'inline-flex', alignItems: 'center', gap: 3, cursor: 'default', paddingRight: 4 }}>
                      <input value={t} onChange={e => setTagPool(p => { const n = { L2: [...(p.L2 || [])], L3: [...(p.L3 || [])], L4: [...(p.L4 || [])] }; n[key][i] = e.target.value; return n; })}
                        style={{ border: 'none', background: 'transparent', color: 'inherit', fontSize: 12, fontFamily: 'inherit', width: t ? undefined : 40, outline: 'none', minWidth: 20 }} placeholder="新" />
                      <span onClick={() => delTag(key, i)} style={{ cursor: 'pointer', opacity: 0.5, fontSize: 12 }}>×</span>
                    </span>
                  ))}
                  <span className="tag tag-default" onClick={() => addTag(key)} style={{ cursor: 'pointer', opacity: 0.6, borderStyle: 'dashed' }}>+</span>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* ── Row 2: 当前持仓 + 新增 ── */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 14, marginBottom: 14 }}>
        {/* 当前持仓 */}
        <div className="card">
          <div className="card-title">当前持仓</div>
          <div style={{ display: 'flex', gap: 6, marginBottom: 12, flexWrap: 'wrap' }}>
            {types.map(t => {
              const isAll = t === '全部';
              const count = isAll ? positions.length : positions.filter(p => p.type === t).length;
              const mv = isAll ? s.total_value : positions.filter(p => p.type === t).reduce((sum, p) => sum + (p.market_value || 0), 0);
              const active = typeFilter === t;
              return (
                <button key={t} onClick={() => setTypeFilter(t)}
                  style={{ padding: '7px 14px', borderRadius: 6, border: '1px solid ' + (active ? 'var(--primary)' : 'var(--border)'), background: active ? 'var(--primary-dim)' : 'transparent', cursor: 'pointer', fontSize: 14, color: active ? 'var(--primary)' : 'var(--text-secondary)', fontWeight: active ? 600 : 400, transition: 'all 0.12s ease' }}>
                  {t} <span style={{ fontFamily: 'var(--font-mono)', fontSize: 12, opacity: 0.7, marginLeft: 4 }}>{count}</span>
                </button>
              );
            })}
          </div>

          <table style={{ width: '100%', fontSize: 15 }}>
            <thead>
              <tr style={{ color: 'var(--muted)', textAlign: 'left', fontSize: 12 }}>
                <th style={{ padding: '6px 10px', fontWeight: 500 }}>标签</th>
                <th style={{ padding: '6px 10px', fontWeight: 500 }}>标的</th>
                <th style={{ padding: '6px 10px', fontWeight: 500 }}>成本</th>
                <th style={{ padding: '6px 10px', fontWeight: 500 }}>持仓</th>
                <th style={{ padding: '6px 10px', fontWeight: 500 }}>现价</th>
                <th style={{ padding: '6px 10px', fontWeight: 500 }}>市值</th>
                <th style={{ padding: '6px 10px', fontWeight: 500 }}>盈亏</th>
                <th style={{ padding: '6px 10px', fontWeight: 500 }}>日涨跌</th>
                <th style={{ padding: '6px 10px', fontWeight: 500 }}></th>
              </tr>
            </thead>
            <tbody>{filtered.map(renderRow)}</tbody>
          </table>
        </div>

        {/* 新增持仓 + 持仓预期 */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          {/* 新增持仓 */}
          <div className="card">
            <div className="card-title">新增持仓</div>
            <form onSubmit={doAdd} style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              <datalist id="type-list">{defaultTypes.map(t => <option key={t} value={t} />)}</datalist>
              <datalist id="cat-list">{(tagPool.L2 || []).map(t => <option key={t} value={t} />)}</datalist>
              <datalist id="tag2-list">{(tagPool.L3 || []).map(t => <option key={t} value={t} />)}</datalist>
              <datalist id="tag3-list">{(tagPool.L4 || []).map(t => <option key={t} value={t} />)}</datalist>

              {/* Search + code */}
              <div style={{ position: 'relative' }}>
                <input value={searchQ} onChange={e => { setSearchQ(e.target.value); doSearch(e.target.value); }}
                  placeholder="搜索代码/名称 如 600519" style={{ ...inputStyle, width: '100%' }} />
                {suggestions.length > 0 && (
                  <div style={{ position: 'absolute', top: '100%', left: 0, right: 0, zIndex: 50, background: 'var(--surface)', border: '1px solid var(--border-strong)', borderRadius: 5, maxHeight: 180, overflow: 'auto' }}>
                    {suggestions.map(s => (
                      <div key={s.code} onClick={() => selectStock(s)} style={{ padding: '7px 10px', cursor: 'pointer', fontSize: 14, borderBottom: '1px solid var(--border)' }}>
                        <span style={{ fontFamily: 'var(--font-mono)', color: 'var(--primary)', marginRight: 8 }}>{s.code}</span>
                        <span>{s.name}</span>
                        <span style={{ float: 'right', color: 'var(--muted)', fontFamily: 'var(--font-mono)', fontSize: 12 }}>{s.close ? '¥' + s.close.toFixed(2) : ''}</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <div style={{ display: 'flex', gap: 8 }}>
                <input name="code" value={formCode} onChange={e => setFormCode(e.target.value)} placeholder="代码" style={inputStyle} />
                <input name="name" value={formName} onChange={e => setFormName(e.target.value)} placeholder="名称" style={inputStyle} />
              </div>
              <div style={{ display: 'flex', gap: 8 }}>
                <input name="type" value={formType} onChange={e => setFormType(e.target.value)} list="type-list" placeholder="类型" style={{ ...inputStyle, flex: 1 }} />
                <input name="cat" list="cat-list" placeholder="地域" style={{ ...inputStyle, flex: 1 }} />
              </div>
              <div style={{ display: 'flex', gap: 8 }}>
                <input name="tag2" list="tag2-list" placeholder="策略" style={{ ...inputStyle, flex: 1 }} />
                <input name="tag3" list="tag3-list" placeholder="行业" style={{ ...inputStyle, flex: 1 }} />
              </div>
              <div style={{ display: 'flex', gap: 8 }}>
                <input name="cost" value={formCost} onChange={e => setFormCost(e.target.value)} placeholder="成本价" type="number" step="any" style={inputStyle} />
                <input name="qty" placeholder="数量" type="number" step="any" style={inputStyle} />
                <button type="submit" style={{ background: 'var(--primary)', color: '#fff', border: 'none', padding: '7px 18px', borderRadius: 5, fontSize: 15, cursor: 'pointer', fontWeight: 500 }}>新增</button>
              </div>
            </form>
          </div>

          {/* 持仓预期 */}
          <div className="card">
            <div className="card-title">持仓预期</div>
            {(data.targets || []).map(t => (
              <div key={t.category} style={{ marginBottom: 10 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 14, marginBottom: 3 }}>
                  <span><Tag category={t.category} /> {t.category}</span>
                  <span style={{ fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--text-secondary)' }}>
                    {t.actual_pct}% / {t.target_pct}%
                    <span style={{ color: Math.abs(t.diff) > 10 ? 'var(--down)' : 'var(--muted)', marginLeft: 4 }}>({(t.diff >= 0 ? '+' : '') + t.diff}%)</span>
                  </span>
                </div>
                <div style={{ height: 5, borderRadius: 3, background: 'var(--border)', position: 'relative', overflow: 'hidden' }}>
                  <div style={{ height: 5, borderRadius: 3, background: 'var(--primary)', width: t.actual_pct + '%', position: 'absolute', transition: 'width 0.3s ease' }} />
                  <div style={{ position: 'absolute', left: t.target_pct + '%', top: -1, width: 2, height: 7, background: 'var(--amber)', borderRadius: 1 }} />
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* 调整弹窗 */}
      {adjust && (
        <div style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.4)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 100 }}
          onClick={() => setAdjust(null)}>
          <div style={{ background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 10, padding: 20, minWidth: 320, boxShadow: 'var(--shadow-lg)' }}
            onClick={e => e.stopPropagation()}>
            <div style={{ fontWeight: 600, marginBottom: 14, fontSize: 14 }}>调整 {adjust.name}</div>
            <div style={{ display: 'flex', gap: 8, marginBottom: 12 }}>
              <select value={adjust.action} onChange={e => setAdjust({ ...adjust, action: e.target.value })}
                style={{ background: 'var(--surface-solid)', border: '1px solid var(--border-strong)', color: 'var(--text)', padding: '6px 10px', borderRadius: 5, fontSize: 15 }}>
                <option value="buy">买入</option><option value="sell">卖出</option>
              </select>
              <input type="number" placeholder="数量" value={adjust.quantity || ''} onChange={e => setAdjust({ ...adjust, quantity: parseFloat(e.target.value) || 0 })}
                style={{ ...inputStyle }} />
              <input type="number" placeholder="价格" value={adjust.price || ''} onChange={e => setAdjust({ ...adjust, price: parseFloat(e.target.value) || 0 })}
                style={{ ...inputStyle }} />
            </div>
            <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
              <button onClick={() => setAdjust(null)} style={{ background: 'transparent', border: '1px solid var(--border)', color: 'var(--muted)', padding: '7px 16px', borderRadius: 5, fontSize: 15, cursor: 'pointer' }}>取消</button>
              <button onClick={doAdjust} style={{ background: 'var(--primary)', color: '#fff', border: 'none', padding: '7px 16px', borderRadius: 5, fontSize: 15, cursor: 'pointer', fontWeight: 500 }}>确认</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
