import React, { useState } from 'react';
import { apiFetch } from '../api';

export default function Screen() {
  const [rules, setRules] = useState({ B1: false, 红砖: false, B1宽松: false, 周线B1: false, B2: false, Tepu: false, 单针: false });
  const [results, setResults] = useState(null);
  const [loading, setLoading] = useState(false);

  const ruleNames = Object.keys(rules);
  const activeRules = ruleNames.filter(r => rules[r]);

  const doSearch = async () => {
    if (!activeRules.length) return;
    setLoading(true);
    const res = await apiFetch('/api/screen', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rules: activeRules })
    });
    setResults(res || []);
    setLoading(false);
  };

  return (
    <div style={{ display: 'flex', gap: 16, height: 'calc(100vh - 100px)' }}>
      <div style={{ width: 200, flexShrink: 0, display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div className="card" style={{ padding: '14px 16px' }}>
          <div className="card-title" style={{ marginBottom: 10 }}>过滤规则</div>
          {ruleNames.map(r => (
            <label key={r} style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6, fontSize: 13, cursor: 'pointer' }}>
              <input type="checkbox" checked={rules[r]} onChange={() => setRules(p => ({ ...p, [r]: !p[r] }))} />
              {r}
            </label>
          ))}
        </div>
        <button className="btn" onClick={doSearch} disabled={loading || !activeRules.length}
          style={{ width: '100%', padding: '10px' }}>
          {loading ? '检索中…' : '开始检索'}
        </button>
      </div>
      <div style={{ flex: 1, overflow: 'auto' }}>
        {results && (
          <div className="card">
            <div className="card-title">检索结果 ({results.length} 只)</div>
            <table style={{ width: '100%', fontSize: 12 }}>
              <thead>
                <tr style={{ color: 'var(--muted)', textAlign: 'left' }}>
                  <th style={{ padding: '4px 8px' }}>股票</th>
                  <th style={{ padding: '4px 8px' }}>匹配规则</th>
                  <th style={{ padding: '4px 8px' }}>评分</th>
                </tr>
              </thead>
              <tbody>
                {results.slice(0, 100).map(r => (
                  <tr key={r.code} style={{ cursor: 'pointer' }}
                    onClick={() => window.open(`/api/stock/kline/${r.code}`, '_blank')}>
                    <td style={{ padding: '4px 8px', color: 'var(--amber)' }}>{r.code} <span style={{ color: 'var(--text)' }}>{r.name}</span></td>
                    <td style={{ padding: '4px 8px' }}>
                      {r.rules.map(rn => <span key={rn} className="tag tag-readable" style={{ marginRight: 4, fontSize: 9 }}>{rn}</span>)}
                    </td>
                    <td style={{ padding: '4px 8px' }}>
                      {r.rules.map(rn => <span key={rn} style={{ fontSize: 10, marginRight: 4 }}>{rn}: {r.details[rn]}</span>)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {!results && !loading && <div style={{ color: 'var(--muted)', padding: 40, textAlign: 'center' }}>选择过滤规则，点击开始检索</div>}
      </div>
    </div>
  );
}
