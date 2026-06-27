import React, { useState, useEffect, useCallback } from 'react';
import { apiFetch } from '../api';

const MOCK_NEWS = [
  { time:'09:32', importance:'must-read', title:'央行宣布下调MLF利率10bp', summary:'利好银行与地产板块，关注资金面变化', source:'财联社' },
  { time:'09:15', importance:'must-read', title:'宁德时代发布固态电池量产时间表', summary:'2027年量产目标，影响新能源估值逻辑', source:'证券时报' },
  { time:'08:50', importance:'readable', title:'北向资金连续5日净流入', summary:'累计流入82亿，偏好消费+半导体', source:'东方财富' },
  { time:'08:30', importance:'readable', title:'半导体设备国产化率突破40%', summary:'中芯国际、北方华创受益明显', source:'科创板日报' },
  { time:'08:10', importance:'ignore', title:'某券商发布研报维持"买入"评级', summary:'目标价上调至2100元', source:'研报' },
  { time:'07:45', importance:'readable', title:'美联储议息会议纪要释放偏鸽信号', summary:'年内降息预期升温，利好新兴市场资金流', source:'Reuters' },
  { time:'07:20', importance:'ignore', title:'某白酒企业参加行业展会', summary:'常规活动，对基本面影响有限', source:'酒业内参' },
];

export default function News() {
  const [filter, setFilter] = useState('all');
  const [keyword, setKeyword] = useState('A股');
  const [loading, setLoading] = useState(false);
  const [newsData, setNewsData] = useState(MOCK_NEWS);

  const fetchNews = useCallback(async (useAI) => {
    setLoading(true);
    const endpoint = useAI ? `/api/news?keyword=${keyword}&limit=15` : `/api/news/raw?keyword=${keyword}&limit=20`;
    const data = await apiFetch(endpoint);
    if (data?.length) {
      setNewsData(data.map(item => ({
        time: item.time || item.datetime || '',
        importance: item.importance || item.level || 'readable',
        title: item.title || '',
        summary: item.summary || item.content || '',
        source: item.source || '',
      })));
    }
    setLoading(false);
  }, [keyword]);

  useEffect(() => { fetchNews(false); }, []);

  const filtered = filter === 'all' ? newsData : newsData.filter(n => n.importance === filter);

  return (
    <div>
      <div className="page-header">
        <h2>信息总览</h2>
        <div className="page-header-actions">
          <input className="form-input" value={keyword} onChange={e => setKeyword(e.target.value)}
            placeholder="关键词" style={{ width: 120, marginRight: 8 }} />
          <button className="btn" onClick={() => fetchNews(true)} disabled={loading}
            style={{ background: 'var(--primary)', color: '#fff', border: 'none', padding: '6px 14px', borderRadius: 4, fontSize: 11, cursor: 'pointer' }}>
            {loading ? '加载中...' : 'AI分级'}
          </button>
          <button className="btn" onClick={() => fetchNews(false)} disabled={loading}>原始</button>
          <span style={{ width: 1, height: 20, background: 'var(--border)', margin: '0 8px' }} />
          {['all', 'must-read', 'readable'].map(f => (
            <button key={f} className="btn" onClick={() => setFilter(f)}
              style={{ border: '1px solid ' + (filter === f ? 'var(--primary)' : 'var(--border)'),
                background: filter === f ? 'var(--primary-dim)' : 'transparent',
                color: filter === f ? 'var(--primary)' : 'var(--muted)', padding: '6px 14px', borderRadius: 4, fontSize: 11, cursor: 'pointer' }}>
              {f === 'all' ? '全部' : f === 'must-read' ? '必读' : '可读'}
            </button>
          ))}
        </div>
      </div>

      <div className="card">
        {filtered.map((item, i) => (
          <div key={i} style={{
            display: 'flex', gap: 14, padding: '12px 0',
            borderBottom: '1px solid rgba(37,42,54,0.06)', alignItems: 'flex-start'
          }}>
            <span style={{ fontSize: 11, color: 'var(--muted)', fontFamily: 'var(--font-mono)', minWidth: 40, paddingTop: 2 }}>
              {item.time}
            </span>
            <span className={`tag ${item.importance === 'must-read' ? 'tag-must-read' : item.importance === 'readable' ? 'tag-readable' : 'tag-ignore'}`}
              style={{ flexShrink: 0, marginTop: 2 }}>
              {item.importance === 'must-read' ? '必读' : item.importance === 'readable' ? '可读' : '忽略'}
            </span>
            <div>
              <div style={{ fontSize: 13, fontWeight: 600 }}>{item.title}</div>
              <div style={{ fontSize: 11, color: 'var(--text-secondary)', marginTop: 2 }}>
                {item.summary} · <span style={{ color: 'var(--muted)' }}>{item.source}</span>
              </div>
            </div>
          </div>
        ))}
        {filtered.length === 0 && (
          <div style={{ padding: 24, textAlign: 'center', color: 'var(--muted)' }}>暂无数据</div>
        )}
      </div>
    </div>
  );
}
