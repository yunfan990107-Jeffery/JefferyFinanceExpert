import React, { useState, useEffect, useRef } from 'react';
import { apiFetch } from '../api';
import Stat from '../components/Stat';
import Tag from '../components/Tag';

export default function Portfolio() {
  const [data, setData] = useState(null);
  const [adjust, setAdjust] = useState(null);
  const [typeFilter, setTypeFilter] = useState('全部');
  const [tagPool, setTagPool] = useState({});

  const load = async () => {
    const r = await apiFetch('/api/portfolio');
    if (r) setData(r);
    const t = await apiFetch('/api/portfolio/tags');
    if (t) setTagPool(t);
  };

  useEffect(() => { load(); }, []);

  const doAdd = async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    await apiFetch('/api/portfolio/add', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        code: f.get('code'), name: f.get('name'), type: f.get('type'),
        category: f.get('cat'), tag2: f.get('tag2'), tag3: f.get('tag3'),
        cost: parseFloat(f.get('cost')), quantity: parseFloat(f.get('qty'))
      })
    });
    load();
    e.target.reset();
  };

  const doAdjust = async () => {
    if (!adjust) return;
    await apiFetch('/api/portfolio/adjust/' + adjust.id, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: adjust.action, quantity: adjust.quantity, price: adjust.price })
    });
    setAdjust(null);
    load();
  };

  const doDelete = async (id) => {
    if (!confirm('确认删除？')) return;
    await apiFetch('/api/portfolio/' + id, { method: 'DELETE' });
    load();
  };

  // Tag pool management
  const saveTags = async () => {
    await apiFetch('/api/portfolio/tags', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(tagPool)
    });
    load();
  };
  const addTag = (lv) => {
    setTagPool(p => {
      const n = { L2: [...(p.L2 || [])], L3: [...(p.L3 || [])], L4: [...(p.L4 || [])] };
      n[lv].push('');
      return n;
    });
  };
  const delTag = (lv, i) => {
    setTagPool(p => {
      const n = { L2: [...(p.L2 || [])], L3: [...(p.L3 || [])], L4: [...(p.L4 || [])] };
      n[lv].splice(i, 1);
      return n;
    });
  };

  if (!data) return <div>加载中…</div>;

  const s = data.summary || {};
  const positions = data.positions || [];
  const allTypes = [];
  positions.forEach(p => { if (!allTypes.includes(p.type)) allTypes.push(p.type); });
  const types = ['全部', ...allTypes];
  const filtered = typeFilter === '全部' ? positions : positions.filter(p => p.type === typeFilter);

  // Row renderer
  const renderRow = (p) => (
    <tr key={p.id} style={{ borderBottom: '1px solid rgba(37,42,54,0.5)' }}>
      <td style={{ padding: '4px 8px' }}>
        <Tag category={p.type} />
        {' '}{(p.category || p.tag2 || p.tag3) ? (
          <span style={{ fontSize: 9, color: 'var(--muted)' }}>
            {[p.category, p.tag2, p.tag3].filter(x => x).join(' ')}
          </span>
        ) : null}
      </td>
      <td style={{ padding: '4px 8px' }}>
        <span style={{ color: 'var(--amber)' }}>{p.code || p.name}</span>
        {p.code && <span style={{ fontSize: 10, color: 'var(--muted)' }}> {p.name}</span>}
      </td>
      <td style={{ padding: '4px 8px', fontFamily: 'var(--font-mono)', fontSize: 11 }}>
        {p.cost ? p.cost.toFixed(2) : '—'}
      </td>
      <td style={{ padding: '4px 8px', fontFamily: 'var(--font-mono)', fontSize: 11 }}>
        {p.quantity}{p.unit}
      </td>
      <td style={{ padding: '4px 8px', fontFamily: 'var(--font-mono)', fontSize: 11 }}>
        {p.close ? p.close.toFixed(2) : '—'}
      </td>
      <td style={{ padding: '4px 8px', fontFamily: 'var(--font-mono)', fontSize: 11 }}>
        {p.market_value ? p.market_value.toLocaleString() : '—'}
      </td>
      <td style={{ padding: '4px 8px', fontFamily: 'var(--font-mono)', fontSize: 11, color: p.pnl_pct >= 0 ? 'var(--up)' : 'var(--down)' }}>
        {(p.pnl_pct >= 0 ? '+' : '') + (p.pnl_pct ? p.pnl_pct.toFixed(1) : '0')}%
      </td>
      <td style={{ padding: '4px 8px', fontFamily: 'var(--font-mono)', fontSize: 10, color: p.day_change >= 0 ? 'var(--up)' : 'var(--down)' }}>
        {(p.day_change >= 0 ? '+' : '') + (p.day_change || 0).toFixed(2)}%
      </td>
      <td style={{ padding: '4px 8px' }}>
        <button onClick={() => setAdjust({ id: p.id, name: p.name, action: 'buy', quantity: 0, price: 0 })}
          style={{ border: 'none', background: 'var(--primary)', color: '#fff', borderRadius: 3, marginRight: 3, padding: '3px 7px', fontSize: 10, cursor: 'pointer' }}>+</button>
        <button onClick={() => setAdjust({ id: p.id, name: p.name, action: 'sell', quantity: 0, price: 0 })}
          style={{ border: '1px solid rgba(239,68,68,0.3)', color: 'var(--down)', background: 'transparent', borderRadius: 3, marginRight: 3, padding: '3px 7px', fontSize: 10, cursor: 'pointer' }}>-</button>
        <button onClick={() => doDelete(p.id)}
          style={{ border: 'none', background: 'transparent', color: '#444', cursor: 'pointer', fontSize: 12 }}>✕</button>
      </td>
    </tr>
  );

  return (
    <div>
      {/* 收益概览 */}
      <div className="card" style={{ marginBottom: 12 }}>
        <div style={{ fontSize: 10, color: 'var(--muted)', marginBottom: 8 }}>收益概览</div>
        <div style={{ display: 'flex', gap: 24 }}>
          <Stat label="累计收益率" val={(s.total_pnl_pct || 0).toFixed(2) + '%'} color={s.total_pnl_pct >= 0 ? 'var(--up)' : 'var(--down)'} />
          <Stat label="总市值" val={'¥' + ((s.total_value || 0) / 10000).toFixed(1) + '万'} />
          <Stat label="总成本" val={'¥' + ((s.total_cost || 0) / 10000).toFixed(1) + '万'} />
          <Stat label="累计盈亏" val={(s.total_pnl >= 0 ? '+' : '') + '¥' + Math.abs(s.total_pnl || 0).toLocaleString()} color={s.total_pnl >= 0 ? 'var(--up)' : 'var(--down)'} />
        </div>
      </div>

      {/* 当前持仓 */}
      <div className="card" style={{ marginBottom: 12 }}>
        <div style={{ fontSize: 10, color: 'var(--muted)', marginBottom: 8 }}>当前持仓</div>
        <div style={{ display: 'flex', gap: 8, marginBottom: 10, flexWrap: 'wrap' }}>
          {types.map(t => {
            const isAll = t === '全部';
            const count = isAll ? positions.length : positions.filter(p => p.type === t).length;
            const mv = isAll ? s.total_value : positions.filter(p => p.type === t).reduce((sum, p) => sum + (p.market_value || 0), 0);
            const active = typeFilter === t;
            return (
              <button key={t} onClick={() => setTypeFilter(t)}
                style={{ padding: '8px 16px', borderRadius: 6, border: '1px solid ' + (active ? 'var(--primary)' : 'var(--border)'),
                  background: active ? 'var(--primary-dim)' : 'var(--surface)', cursor: 'pointer', textAlign: 'center', minWidth: 80 }}>
                <div style={{ fontSize: 12, color: active ? 'var(--primary)' : 'var(--muted)' }}>{t}</div>
                <div style={{ fontSize: 11, color: 'var(--text)', marginTop: 2 }}>{count} 只</div>
                <div style={{ fontSize: 13, fontWeight: 700, fontFamily: 'var(--font-mono)', color: active ? 'var(--primary)' : 'var(--text)', marginTop: 3 }}>
                  ¥{(mv / 10000).toFixed(1)}万
                </div>
              </button>
            );
          })}
        </div>
        <table style={{ width: '100%', fontSize: 12 }}>
          <thead>
            <tr style={{ color: 'var(--muted)', textAlign: 'left' }}>
              <th style={{ padding: '4px 8px' }}>标签</th>
              <th style={{ padding: '4px 8px' }}>标的</th>
              <th style={{ padding: '4px 8px' }}>成本</th>
              <th style={{ padding: '4px 8px' }}>持仓</th>
              <th style={{ padding: '4px 8px' }}>现价</th>
              <th style={{ padding: '4px 8px' }}>市值</th>
              <th style={{ padding: '4px 8px' }}>盈亏</th>
              <th style={{ padding: '4px 8px' }}>日涨跌</th>
              <th style={{ padding: '0px 8px' }}></th>
            </tr>
          </thead>
          <tbody>
            {filtered.map(renderRow)}
          </tbody>
        </table>
      </div>

      {/* 持仓预期 + 新增持仓 */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
        <div className="card">
          <div style={{ fontSize: 10, color: 'var(--muted)', marginBottom: 8 }}>持仓预期</div>
          {(data.targets || []).map(t => (
            <div key={t.category} style={{ marginBottom: 10 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11, marginBottom: 2 }}>
                <span><Tag category={t.category} /> {t.category}</span>
                <span style={{ fontFamily: 'var(--font-mono)', fontSize: 10 }}>
                  {t.actual_pct}% / {t.target_pct}%{' '}
                  <span style={{ color: Math.abs(t.diff) > 10 ? 'var(--down)' : 'var(--muted)' }}>
                    {(t.diff >= 0 ? '+' : '') + t.diff}%
                  </span>
                </span>
              </div>
              <div style={{ height: 6, borderRadius: 3, background: 'var(--border)', position: 'relative' }}>
                <div style={{ height: 6, borderRadius: 3, background: 'var(--primary)', width: t.actual_pct + '%', position: 'absolute' }} />
                <div style={{ position: 'absolute', left: t.target_pct + '%', top: -2, width: 2, height: 10, background: 'var(--amber)', borderRadius: 1 }} />
              </div>
            </div>
          ))}
        </div>
        <div className="card">
          <div style={{ fontSize: 10, color: 'var(--muted)', marginBottom: 8 }}>新增持仓</div>
          <form onSubmit={doAdd} style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            <div style={{ display: 'flex', gap: 8 }}>
              <input name="type" placeholder="类型(股票/黄金/现金)" style={{ background: 'var(--surface-solid)', border: '1px solid var(--border-strong)', color: 'var(--text)', padding: '5px 8px', borderRadius: 4, fontSize: 11, flex: 1 }} />
              <input name="code" placeholder="代码" style={{ background: 'var(--surface-solid)', border: '1px solid var(--border-strong)', color: 'var(--text)', padding: '5px 8px', borderRadius: 4, fontSize: 11, flex: 1 }} />
              <input name="name" placeholder="名称" style={{ background: 'var(--surface-solid)', border: '1px solid var(--border-strong)', color: 'var(--text)', padding: '5px 8px', borderRadius: 4, fontSize: 11, flex: 1 }} />
            </div>
            <div style={{ display: 'flex', gap: 8 }}>
              <input name="cat" placeholder="地域" style={{ background: 'var(--surface-solid)', border: '1px solid var(--border-strong)', color: 'var(--text)', padding: '5px 8px', borderRadius: 4, fontSize: 11, width: 80 }} />
              <input name="tag2" placeholder="策略" style={{ background: 'var(--surface-solid)', border: '1px solid var(--border-strong)', color: 'var(--text)', padding: '5px 8px', borderRadius: 4, fontSize: 11, width: 80 }} />
              <input name="tag3" placeholder="行业" style={{ background: 'var(--surface-solid)', border: '1px solid var(--border-strong)', color: 'var(--text)', padding: '5px 8px', borderRadius: 4, fontSize: 11, flex: 1 }} />
            </div>
            <div style={{ display: 'flex', gap: 8 }}>
              <input name="cost" placeholder="成本价" type="number" step="any" style={{ background: 'var(--surface-solid)', border: '1px solid var(--border-strong)', color: 'var(--text)', padding: '5px 8px', borderRadius: 4, fontSize: 11, flex: 1 }} />
              <input name="qty" placeholder="数量" type="number" step="any" style={{ background: 'var(--surface-solid)', border: '1px solid var(--border-strong)', color: 'var(--text)', padding: '5px 8px', borderRadius: 4, fontSize: 11, flex: 1 }} />
              <button type="submit" style={{ background: 'var(--primary)', color: '#fff', border: 'none', padding: '6px 14px', borderRadius: 4, fontSize: 11, cursor: 'pointer', flex: 0.6 }}>新增</button>
            </div>
          </form>
        </div>
      </div>

      {/* 标签管理 */}
      <div className="card" style={{ marginTop: 12 }}>
        <div style={{ fontSize: 10, color: 'var(--muted)', marginBottom: 8, display: 'flex', justifyContent: 'space-between' }}>
          <span>标签管理</span>
          <button onClick={saveTags} style={{ border: '1px solid var(--border)', background: 'transparent', color: 'var(--muted)', fontSize: 9, padding: '2px 8px', borderRadius: 3, cursor: 'pointer' }}>保存标签</button>
        </div>
        <div style={{ display: 'flex', gap: 12 }}>
          {['L2地域', 'L3策略', 'L4行业'].map((lv, idx) => {
            const key = ['L2', 'L3', 'L4'][idx];
            return (
              <div key={key} style={{ flex: 1 }}>
                <div style={{ fontSize: 10, color: 'var(--muted)', marginBottom: 4 }}>{lv}</div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
                  {(tagPool[key] || []).map((t, i) => (
                    <div key={i} style={{ display: 'flex', gap: 3 }}>
                      <input value={t} onChange={e => setTagPool(p => {
                        const n = { L2: [...(p.L2 || [])], L3: [...(p.L3 || [])], L4: [...(p.L4 || [])] };
                        n[key][i] = e.target.value;
                        return n;
                      })} placeholder="标签名"
                        style={{ background: 'var(--surface-solid)', border: '1px solid var(--border-strong)', color: 'var(--text)', padding: '3px 6px', borderRadius: 3, fontSize: 11, flex: 1 }} />
                      <span onClick={() => delTag(key, i)} style={{ cursor: 'pointer', color: 'var(--muted)', fontSize: 11, padding: '3px 0' }}>✕</span>
                    </div>
                  ))}
                  <button onClick={() => addTag(key)} style={{ border: '1px dashed var(--border)', background: 'transparent', color: 'var(--muted)', fontSize: 9, padding: '3px 6px', borderRadius: 3, cursor: 'pointer' }}>+ 添加</button>
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* 调整弹窗 */}
      {adjust && (
        <div style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.5)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 100 }}
          onClick={() => setAdjust(null)}>
          <div style={{ background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 8, padding: 16, minWidth: 300 }}
            onClick={e => e.stopPropagation()}>
            <div style={{ marginBottom: 10 }}>调整 {adjust.name}</div>
            <div style={{ display: 'flex', gap: 8, marginBottom: 10 }}>
              <select value={adjust.action}
                onChange={e => setAdjust({ ...adjust, action: e.target.value })}
                style={{ background: '#0B0E14', border: '1px solid #252A36', color: '#E6E8EC', padding: '5px 8px', borderRadius: 4, fontSize: 11 }}>
                <option value="buy">买入</option>
                <option value="sell">卖出</option>
              </select>
              <input type="number" placeholder="数量" value={adjust.quantity || ''}
                onChange={e => setAdjust({ ...adjust, quantity: parseFloat(e.target.value) || 0 })}
                style={{ background: '#0B0E14', border: '1px solid #252A36', color: '#E6E8EC', padding: '5px 8px', borderRadius: 4, fontSize: 11, flex: 1 }} />
              <input type="number" placeholder="价格" value={adjust.price || ''}
                onChange={e => setAdjust({ ...adjust, price: parseFloat(e.target.value) || 0 })}
                style={{ background: '#0B0E14', border: '1px solid #252A36', color: '#E6E8EC', padding: '5px 8px', borderRadius: 4, fontSize: 11, flex: 1 }} />
            </div>
            <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
              <button onClick={() => setAdjust(null)} style={{ background: 'transparent', border: '1px solid #252A36', color: '#7A8290', padding: '6px 14px', borderRadius: 4, fontSize: 11, cursor: 'pointer' }}>取消</button>
              <button onClick={doAdjust} style={{ background: 'var(--primary)', color: '#fff', border: 'none', padding: '6px 14px', borderRadius: 4, fontSize: 11, cursor: 'pointer' }}>确认</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
