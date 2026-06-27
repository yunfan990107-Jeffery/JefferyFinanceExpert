import React, { useState, useEffect } from 'react';
import { apiFetch } from '../api';

export default function Dashboard({ onNavigate }) {
  const [indices, setIndices] = useState([]);
  const [news, setNews] = useState([]);
  const [newsTab, setNewsTab] = useState('国内');
  const [portfolio, setPortfolio] = useState(null);

  useEffect(() => {
    apiFetch('/api/market/indices').then(setIndices);
    apiFetch('/api/news').then(d => setNews(d || []));
    apiFetch('/api/portfolio').then(d => setPortfolio(d?.positions || []));
  }, []);

  const now = new Date();
  const timeStr = `${now.getFullYear()}/${now.getMonth()+1}/${now.getDate()} ${String(now.getHours()).padStart(2,'0')}:${String(now.getMinutes()).padStart(2,'0')}:${String(now.getSeconds()).padStart(2,'0')}`;

  const gradedNews = (news || []).map(n => ({ ...n, grade: n.grade || (n.source === '财联社' ? '必读' : '可读') }));

  return (
    <div>
      <div className="card" style={{ marginBottom: 16 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 12 }}>
          <span className="card-title" style={{ margin: 0 }}>仪表盘</span>
          <span style={{ fontSize: 11, color: 'var(--muted)' }}>{timeStr}</span>
        </div>
        <div style={{ display: 'flex', gap: 8, marginBottom: 12 }}>
          <button className="btn" style={{ fontSize: 10, padding: '3px 10px' }} onClick={() => window.location.reload()}>刷新</button>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(140px, 1fr))', gap: 8 }}>
          {(indices || []).map(idx => (
            <div key={idx.code} className="card" style={{ padding: '10px 14px', cursor: 'pointer' }}>
              <div style={{ fontSize: 11, color: 'var(--muted)' }}>{idx.name}</div>
              <div style={{ fontSize: 18, fontFamily: 'var(--font-mono)', fontWeight: 700, marginTop: 4 }}>
                {idx.close?.toLocaleString()}
              </div>
              <div style={{ fontSize: 12, fontFamily: 'var(--font-mono)', marginTop: 2,
                color: (idx.change_pct || 0) >= 0 ? 'var(--up)' : 'var(--down)' }}>
                {(idx.change_pct >= 0 ? '+' : '') + (idx.change_pct || 0).toFixed(2)}%
              </div>
            </div>
          ))}
        </div>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
        <div className="card">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
            <span className="card-title" style={{ margin: 0 }}>📰 要闻</span>
            {['国内', '国际'].map(tab => (
              <button key={tab} onClick={() => setNewsTab(tab)}
                style={{ padding: '3px 10px', borderRadius: 4,
                  border: '1px solid ' + (newsTab === tab ? 'var(--primary)' : 'transparent'),
                  background: newsTab === tab ? 'var(--primary-dim)' : 'transparent',
                  color: newsTab === tab ? 'var(--primary)' : 'var(--muted)',
                  fontSize: 11, cursor: 'pointer' }}>
                {tab}
              </button>
            ))}
          </div>
          {gradedNews.slice(0, 8).map((item, i) => (
            <div key={i} style={{ padding: '6px 0', borderBottom: '1px solid rgba(37,42,54,0.06)', fontSize: 12 }}>
              <span className={`tag tag-${item.grade === '必读' ? 'must-read' : 'readable'}`}
                style={{ marginRight: 8, fontSize: 9, padding: '1px 5px' }}>
                {item.grade || '可读'}
              </span>
              {item.title}
              <span style={{ color: 'var(--muted)', fontSize: 10, marginLeft: 8 }}>{item.source}</span>
            </div>
          ))}
        </div>

        {portfolio && portfolio.length > 0 && (
          <div className="card">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
              <span className="card-title" style={{ margin: 0 }}>💼 我的持仓</span>
              <span style={{ fontSize: 12, color: 'var(--primary)', cursor: 'pointer' }}
                onClick={() => onNavigate('portfolio')}>详情 →</span>
            </div>
            {portfolio.slice(0, 6).map((p, i) => (
              <div key={i} style={{ display: 'flex', justifyContent: 'space-between', padding: '4px 0', fontSize: 12 }}>
                <span>{p.name}</span>
                <span style={{ fontFamily: 'var(--font-mono)', color: p.pnl_pct >= 0 ? 'var(--up)' : 'var(--down)' }}>
                  {(p.pnl_pct >= 0 ? '+' : '') + (p.pnl_pct || 0).toFixed(2)}%
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
