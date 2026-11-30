import React, { useState, useEffect, useRef } from 'react';
import Chart from 'chart.js/auto';
import ChartDataLabels from 'chartjs-plugin-datalabels';
import { apiFetch } from '../api';
import Stat from '../components/Stat';
import Tag from '../components/Tag';
import WatchToggleButton from '../components/WatchToggleButton';


const inputStyle = { background: 'var(--surface-solid)', border: '1px solid var(--border-strong)', color: 'var(--text)', padding: '10px 13px', borderRadius: 5, fontSize: 15, flex: 1 };
const defaultTypes = ['股票', 'ETF', '基金', '债券', '黄金', '现金及存款'];

export default function Portfolio() {
  const [data, setData] = useState(null);
  const [adjust, setAdjust] = useState(null);
  const [typeFilter, setTypeFilter] = useState('全部');
  const [tagPool, setTagPool] = useState({});
  const [curveData, setCurveData] = useState([]);
  const [showTagEdit, setShowTagEdit] = useState(false);
  const [page, setPage] = useState(1);
  const [editingCell, setEditingCell] = useState(null); // {id, field, value}
  const [editValue, setEditValue] = useState('');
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
      L1: { key: 'type', label: 'L1 大类', colors: { '股票':'#DC2626','ETF':'#7C3AED','基金':'#2563EB','黄金':'#D97706','债券':'#059669','现金及存款':'#64748B' } },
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
            tooltip: { position: 'nearest', callbacks: { label: ctx => `${ctx.label}: ${(ctx.raw/total*100).toFixed(1)}% (¥${(ctx.raw/10000).toFixed(1)}万)` } },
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

  // Inline editing
  const startEdit = (id, field, currentValue) => {
    setEditingCell({ id, field });
    setEditValue(String(currentValue || ''));
  };
  const saveEdit = async () => {
    if (!editingCell) return;
    const { id, field } = editingCell;
    const val = parseFloat(editValue) || 0;
    if (field === 'cost') {
      await apiFetch('/api/portfolio/adjust/' + id, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'update', field: 'cost', value: val }),
      });
    } else if (field === 'quantity') {
      await apiFetch('/api/portfolio/adjust/' + id, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'update', field: 'quantity', value: val }),
      });
    }
    setEditingCell(null);
    load();
  };

  const EditableCell = ({ id, field, value, format, style }) => {
    if (editingCell?.id === id && editingCell?.field === field) {
      return (
        <td style={{ padding: 0 }}>
          <input value={editValue} onChange={e => setEditValue(e.target.value)}
            onBlur={saveEdit} onKeyDown={e => e.key === 'Enter' && saveEdit()}
            autoFocus
            style={{ width: '100%', padding: '6px 10px', border: '2px solid var(--primary)', borderRadius: 4, fontSize: 13, fontFamily: 'var(--font-mono)', outline: 'none', background: 'var(--surface)' }} />
        </td>
      );
    }
    return (
      <td onClick={() => startEdit(id, field, value)} style={{ ...style, cursor: 'pointer' }}>
        {format ? format(value) : (value || '—')}
      </td>
    );
  };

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

  // Reset page when filter changes
  useEffect(() => { setPage(1); }, [typeFilter]);

  if (!data) return <div style={{ padding: 40, color: 'var(--muted)' }}>加载中…</div>;

  const s = data.summary || {};
  const positions = data.positions || [];
  const allTypes = [...defaultTypes];
  positions.forEach(p => { if (!allTypes.includes(p.type)) allTypes.push(p.type); });
  const types = ['全部', ...allTypes];
  const filtered = typeFilter === '全部' ? positions : positions.filter(p => p.type === typeFilter);

  // Group by type
  const grouped = {};
  filtered.forEach(p => {
    const t = p.type || '其他';
    if (!grouped[t]) grouped[t] = [];
    grouped[t].push(p);
  });
  const groupKeys = Object.keys(grouped).sort();

  // Pagination: flatten all rows, slice by page
  const PAGE_SIZE = 10;
  const allRows = [];
  groupKeys.forEach(k => allRows.push(...grouped[k]));
  const totalPages = Math.max(1, Math.ceil(allRows.length / PAGE_SIZE));
  const pageRows = allRows.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);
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
      <section className="card">
        <h2 className="card-title">历史持仓看板</h2>
        <p>此处保留旧账户记录。当前实盘持仓、资产目标和资金安排见投资总览。</p>
        <a className="btn" href="/?invest=overview">打开投资总览</a>
      </section>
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
          <div style={{ fontSize: 11, color: 'var(--muted)', marginBottom: 6 }}>
            持仓市值回溯（按当前份额，不代表历史收益率）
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
                <div style={{ width: 130, height: 130, margin: '0 auto', overflow: 'visible' }}><canvas ref={donutRefs[lv]} /></div>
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

      {/* ── Row 2: 当前持仓 ── */}
      <div className="card" style={{ marginBottom: 14 }}>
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

          {/* Grouped sub-tables */}
          {groupKeys.map(gk => {
            const rows = grouped[gk];
            const isCash = gk === '现金及存款';
            const gmv = rows.reduce((sum, p) => sum + (p.market_value || 0), 0);
            return (
              <div key={gk} style={{ marginBottom: 10 }}>
                <div style={{ fontSize: 14, color: 'var(--amber)', marginBottom: 6, fontWeight: 600 }}>
                  ▸ {gk} ({rows.length}笔 · ¥{(gmv/10000).toFixed(1)}万)
                </div>
                <table style={{ width: '100%', fontSize: 15 }}>
                  <thead>
                    <tr style={{ color: 'var(--muted)', textAlign: 'left', fontSize: 12 }}>
                      {isCash ? (
                        <>
                          <th style={{ padding: '6px 10px', fontWeight: 500 }}>名称</th>
                          <th style={{ padding: '6px 10px', fontWeight: 500 }}>标签</th>
                          <th style={{ padding: '6px 10px', fontWeight: 500 }}>金额</th>
                          <th style={{ padding: '6px 10px', fontWeight: 500 }}></th>
                        </>
                      ) : (
                        <>
                          <th style={{ padding: '6px 10px', fontWeight: 500 }}>标签</th>
                          <th style={{ padding: '6px 10px', fontWeight: 500 }}>标的</th>
                          <th style={{ padding: '6px 10px', fontWeight: 500 }}>成本</th>
                          <th style={{ padding: '6px 10px', fontWeight: 500 }}>持仓</th>
                          <th style={{ padding: '6px 10px', fontWeight: 500 }}>现价</th>
                          <th style={{ padding: '6px 10px', fontWeight: 500 }}>市值</th>
                          <th style={{ padding: '6px 10px', fontWeight: 500 }}>盈亏</th>
                          <th style={{ padding: '6px 10px', fontWeight: 500 }}>最新涨跌</th>
                          <th style={{ padding: '6px 10px', fontWeight: 500 }}></th>
                        </>
                      )}
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map(p => (
                      <tr key={p.id}>
                        {isCash ? (
                          <>
                            <td style={{ padding: '6px 10px', fontSize: 14 }}>{p.name}</td>
                            <td style={{ padding: '6px 10px' }}><Tag category={p.type} /></td>
                            <td style={{ padding: '6px 10px', fontFamily: 'var(--font-mono)', fontSize: 14, fontWeight: 600 }}>
                              ¥{(p.market_value || 0).toLocaleString()}
                            </td>
                          </>
                        ) : (
                          <>
                            <td style={{ padding: '6px 10px' }}>
                              <Tag category={p.type} />
                              {(p.category || p.tag2 || p.tag3) ? <span style={{ fontSize: 10, color: 'var(--muted)', marginLeft: 4 }}>{[p.category, p.tag2, p.tag3].filter(x => x).join(' · ')}</span> : null}
                            </td>
                            <td style={{ padding: '6px 10px' }}>
                              <span style={{ color: 'var(--primary)', fontFamily: 'var(--font-mono)', fontSize: 14 }}>{p.code || p.name}</span>
                              {p.code && <span style={{ fontSize: 13, color: 'var(--text)' }}> {p.name}</span>}
                            </td>
                            <EditableCell id={p.id} field="cost" value={p.cost} format={v => v ? v.toFixed(2) : '—'}
                              style={{ padding: '6px 10px', fontFamily: 'var(--font-mono)', fontSize: 13, color: 'var(--text-secondary)' }} />
                            <EditableCell id={p.id} field="quantity" value={p.quantity} format={v => v ? v + p.unit : '—'}
                              style={{ padding: '6px 10px', fontFamily: 'var(--font-mono)', fontSize: 13 }} />
                            <td style={{ padding: '6px 10px', fontFamily: 'var(--font-mono)', fontSize: 13 }}>{p.close ? p.close.toFixed(2) : '—'}</td>
                            <td style={{ padding: '6px 10px', fontFamily: 'var(--font-mono)', fontSize: 13 }}>{(p.market_value || 0).toLocaleString()}</td>
                            <td style={{ padding: '6px 10px', fontFamily: 'var(--font-mono)', fontSize: 13, color: p.pnl_pct >= 0 ? 'var(--up)' : 'var(--down)', fontWeight: 600 }}>
                              {(p.pnl_pct >= 0 ? '+' : '') + (p.pnl_pct || 0).toFixed(1)}%
                            </td>
                            <td style={{ padding: '6px 10px', fontFamily: 'var(--font-mono)', fontSize: 12, color: p.day_change >= 0 ? 'var(--up)' : 'var(--down)' }}>
                              {(p.day_change >= 0 ? '+' : '') + (p.day_change || 0).toFixed(2)}%
                            </td>
                          </>
                        )}
                        <td style={{ padding: '6px 10px', whiteSpace: 'nowrap' }}>
                          {!isCash && p.code && <WatchToggleButton code={p.code} name={p.name} compact />}
                          <button onClick={() => setAdjust({ id: p.id, name: p.name, action: 'buy', quantity: 0, price: 0 })}
                            style={{ border: 'none', background: 'var(--primary)', color: '#fff', borderRadius: 3, marginRight: 4, padding: '3px 8px', fontSize: 12, cursor: 'pointer' }}>+</button>
                          <button onClick={() => setAdjust({ id: p.id, name: p.name, action: 'sell', quantity: 0, price: 0 })}
                            style={{ border: '1px solid rgba(220,38,38,0.3)', color: 'var(--down)', background: 'transparent', borderRadius: 3, marginRight: 4, padding: '3px 8px', fontSize: 12, cursor: 'pointer' }}>-</button>
                          <button onClick={() => doDelete(p.id)} style={{ border: 'none', background: 'transparent', color: '#94A3B8', cursor: 'pointer', fontSize: 15, padding: '0 2px' }}>×</button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            );
          })}

          {/* Pagination */}
          {totalPages > 1 && (
            <div style={{ display: 'flex', justifyContent: 'center', gap: 10, marginTop: 12 }}>
              <button onClick={() => setPage(p => Math.max(1, p - 1))} disabled={page <= 1}
                style={{ border: '1px solid var(--border)', background: 'transparent', color: page <= 1 ? 'var(--border)' : 'var(--text)', padding: '5px 16px', borderRadius: 4, fontSize: 14, cursor: page <= 1 ? 'default' : 'pointer' }}>‹</button>
              <span style={{ fontSize: 14, color: 'var(--muted)', padding: '5px 0', fontFamily: 'var(--font-mono)' }}>{page}/{totalPages}</span>
              <button onClick={() => setPage(p => Math.min(totalPages, p + 1))} disabled={page >= totalPages}
                style={{ border: '1px solid var(--border)', background: 'transparent', color: page >= totalPages ? 'var(--border)' : 'var(--text)', padding: '5px 16px', borderRadius: 4, fontSize: 14, cursor: page >= totalPages ? 'default' : 'pointer' }}>›</button>
            </div>
          )}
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
