import React, { useState } from 'react';
import { apiFetch } from '../api';
import KlineChart from '../components/KlineChart';

export default function Screen() {
  const [rules, setRules] = useState({ B1: false, 红砖: false, B1宽松: false, 周线B1: false, B2: false, Tepu: false, 单针: false });
  const [results, setResults] = useState(null);
  const [loading, setLoading] = useState(false);
  const [page, setPage] = useState(1);
  const [selectedCode, setSelectedCode] = useState(null);
  const [klineData, setKlineData] = useState(null);
  const [subIndicator, setSubIndicator] = useState('macd');
  const [selectedIndustries, setSelectedIndustries] = useState([]);
  const [industryQuery, setIndustryQuery] = useState('');
  const [allIndustries, setAllIndustries] = useState([]);
  const [showIndustryDrop, setShowIndustryDrop] = useState(false);
  const dropRef = React.useRef(null);
  const PAGE_SIZE = 15;

  // Load industries list once
  React.useEffect(() => {
    apiFetch('/api/stock/industries').then(d => d && setAllIndustries(d));
    // Close dropdown on outside click
    const h = e => { if (dropRef.current && !dropRef.current.contains(e.target)) setShowIndustryDrop(false); };
    document.addEventListener('mousedown', h);
    return () => document.removeEventListener('mousedown', h);
  }, []);

  const filteredIndustries = allIndustries.filter(i =>
    !selectedIndustries.includes(i) && i.includes(industryQuery)
  ).slice(0, 10);

  const addIndustry = (ind) => {
    setSelectedIndustries([...selectedIndustries, ind]);
    setIndustryQuery('');
    setShowIndustryDrop(false);
  };
  const removeIndustry = (ind) => {
    setSelectedIndustries(selectedIndustries.filter(i => i !== ind));
  };

  const ruleNames = Object.keys(rules);
  const activeRules = ruleNames.filter(r => rules[r]);

  const showKline = async (code) => {
    setSelectedCode(code);
    setKlineData(null);
    const d = await apiFetch('/api/stock/kline/' + code + '?days=250');
    console.log('kline fetch:', code, d?.length);
    if (d?.length) setKlineData(d);
  };

  const doSearch = async () => {
    if (!activeRules.length) return;
    setLoading(true);
    const res = await apiFetch('/api/screen', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rules: activeRules })
    });
    setResults(res || []);
    // Filter out ETFs + 创业板 + 科创板
    const filtered = (res || []).filter(r => {
      const c = r.code;
      if (c.startsWith('51') || c.startsWith('56') || c.startsWith('58') || c.startsWith('159') || c.startsWith('16')) return false; // ETF
      if (c.startsWith('30')) return false;  // 创业板
      if (c.startsWith('688')) return false; // 科创板
      return true;
    });
    // Filter by industry (OR logic)
    let finalResults = filtered;
    if (selectedIndustries.length > 0) {
      finalResults = filtered.filter(r => selectedIndustries.includes(r.industry));
    }
    setResults(finalResults);
    setPage(1);
    setLoading(false);
  };

  return (
    <div style={{ display: 'flex', gap: 16, height: 'calc(100vh - 100px)' }}>
      <div style={{ width: 200, flexShrink: 0, display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div className="card" style={{ padding: '14px 16px' }}>
          <div className="card-title" style={{ marginBottom: 10 }}>行业过滤</div>
          <div ref={dropRef} style={{ position: 'relative' }}>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, padding: '6px 8px', background: 'var(--surface-solid)', border: '1px solid var(--border-strong)', borderRadius: 5, minHeight: 34, alignItems: 'center', cursor: 'text' }}
              onClick={() => setShowIndustryDrop(true)}>
              {selectedIndustries.map(ind => (
                <span key={ind} className="tag tag-equity" style={{ display: 'inline-flex', alignItems: 'center', gap: 3, fontSize: 11, padding: '2px 8px', cursor: 'default' }}>
                  {ind}
                  <span onClick={e => { e.stopPropagation(); removeIndustry(ind); }} style={{ cursor: 'pointer', opacity: 0.6, fontSize: 13, marginLeft: 2 }}>×</span>
                </span>
              ))}
              <input value={industryQuery} onChange={e => { setIndustryQuery(e.target.value); setShowIndustryDrop(true); }}
                onFocus={() => setShowIndustryDrop(true)}
                placeholder={selectedIndustries.length ? '' : '搜索行业...'}
                style={{ border: 'none', outline: 'none', flex: 1, minWidth: 60, fontSize: 13, fontFamily: 'inherit', background: 'transparent' }} />
            </div>
            {showIndustryDrop && filteredIndustries.length > 0 && (
              <div style={{ position: 'absolute', top: '100%', left: 0, right: 0, zIndex: 50, background: 'var(--surface)', border: '1px solid var(--border-strong)', borderRadius: 5, maxHeight: 180, overflow: 'auto' }}>
                {filteredIndustries.map(ind => (
                  <div key={ind} onClick={() => addIndustry(ind)} style={{ padding: '7px 10px', cursor: 'pointer', fontSize: 13, borderBottom: '1px solid var(--border)' }}>
                    {ind}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
        <div className="card" style={{ padding: '14px 16px' }}>
          <div className="card-title" style={{ marginBottom: 10 }}>过滤规则</div>
          {ruleNames.map(r => (
            <label key={r} style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6, fontSize: 14, cursor: 'pointer' }}>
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
            <table style={{ width: '100%', fontSize: 13 }}>
              <thead>
                <tr style={{ color: 'var(--muted)', textAlign: 'left' }}>
                  <th style={{ padding: '6px 10px' }}>股票</th>
                  <th style={{ padding: '6px 10px' }}>所属行业</th>
                  <th style={{ padding: '6px 10px' }}>所属概念</th>
                  <th style={{ padding: '6px 10px' }}>匹配规则</th>
                  <th style={{ padding: '6px 10px' }}>评分</th>
                </tr>
              </thead>
              <tbody>
                {results.slice((page-1)*PAGE_SIZE, page*PAGE_SIZE).map(r => (
                  <tr key={r.code} style={{ cursor: 'pointer', borderBottom: '1px solid var(--border)', background: selectedCode === r.code ? 'var(--primary-dim)' : 'transparent' }}
                    onClick={() => showKline(r.code)}>
                    <td style={{ padding: '6px 10px' }}>
                      <span style={{ fontFamily: 'var(--font-mono)', color: 'var(--primary)', fontWeight: 600 }}>{r.code}</span>
                      {r.name && r.name !== r.code && <span style={{ color: 'var(--text)', marginLeft: 8 }}>{r.name}</span>}
                    </td>
                    <td style={{ padding: '6px 10px', maxWidth: 200 }}>
                      {r.industry ? <span className="tag tag-equity" style={{ marginRight: 3, marginBottom: 2, fontSize: 10 }}>{r.industry}</span> : null}
                    </td>
                    <td style={{ padding: '6px 10px', maxWidth: 300 }}>
                      {r.concepts ? r.concepts.split('|').slice(0, 5).map(c => (
                        <span key={c} className="tag tag-default" style={{ marginRight: 3, marginBottom: 2, fontSize: 10 }}>{c.replace('概念','')}</span>
                      )) : null}
                    </td>
                    <td style={{ padding: '6px 10px' }}>
                      {r.rules.map(rn => <span key={rn} className="tag tag-readable" style={{ marginRight: 4, fontSize: 10 }}>{rn}</span>)}
                    </td>
                    <td style={{ padding: '6px 10px', fontSize: 11 }}>
                      {r.rules.map(rn => <span key={rn} style={{ marginRight: 4 }}>{rn}: {r.details[rn]}</span>)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {results.length > PAGE_SIZE && (
              <div style={{ display: 'flex', justifyContent: 'center', gap: 10, marginTop: 12 }}>
                <button onClick={() => setPage(p => Math.max(1, p-1))} disabled={page <= 1}
                  style={{ border: '1px solid var(--border)', background: 'transparent', color: page <= 1 ? 'var(--border)' : 'var(--text)', padding: '5px 14px', borderRadius: 4, fontSize: 13, cursor: page <= 1 ? 'default' : 'pointer' }}>‹ 上一页</button>
                <span style={{ fontSize: 13, color: 'var(--muted)', padding: '5px 0' }}>{page} / {Math.ceil(results.length / PAGE_SIZE)}</span>
                <button onClick={() => setPage(p => Math.min(Math.ceil(results.length / PAGE_SIZE), p+1))} disabled={page >= Math.ceil(results.length / PAGE_SIZE)}
                  style={{ border: '1px solid var(--border)', background: 'transparent', color: page >= Math.ceil(results.length / PAGE_SIZE) ? 'var(--border)' : 'var(--text)', padding: '5px 14px', borderRadius: 4, fontSize: 13, cursor: page >= Math.ceil(results.length / PAGE_SIZE) ? 'default' : 'pointer' }}>下一页 ›</button>
              </div>
            )}
          </div>
        )}
        {selectedCode && klineData && (
          <div className="card" style={{ marginTop: 12 }}>
            <div className="card-title">{selectedCode} K线图</div>
            <KlineChart data={klineData} height={500} subIndicator={subIndicator} />
            <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
              <button onClick={() => setSubIndicator('macd')}
                style={{ padding: '4px 14px', borderRadius: 4, border: '1px solid ' + (subIndicator === 'macd' ? 'var(--primary)' : 'var(--border)'), background: subIndicator === 'macd' ? 'var(--primary-dim)' : 'transparent', color: subIndicator === 'macd' ? 'var(--primary)' : 'var(--muted)', fontSize: 13, cursor: 'pointer', fontFamily: 'var(--font-mono)', fontWeight: 600 }}>MACD</button>
              <button onClick={() => setSubIndicator('kdj')}
                style={{ padding: '4px 14px', borderRadius: 4, border: '1px solid ' + (subIndicator === 'kdj' ? 'var(--primary)' : 'var(--border)'), background: subIndicator === 'kdj' ? 'var(--primary-dim)' : 'transparent', color: subIndicator === 'kdj' ? 'var(--primary)' : 'var(--muted)', fontSize: 13, cursor: 'pointer', fontFamily: 'var(--font-mono)', fontWeight: 600 }}>KDJ</button>
            </div>
          </div>
        )}
        {!results && !loading && <div style={{ color: 'var(--muted)', padding: 40, textAlign: 'center' }}>选择过滤规则，点击开始检索</div>}
      </div>
    </div>
  );
}
