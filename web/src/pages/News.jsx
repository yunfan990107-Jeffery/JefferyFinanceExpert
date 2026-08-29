import React, { useCallback, useEffect, useRef, useState } from 'react';
import { apiFetch, apiRequest } from '../api';
import './news.css';

const EMPTY_OVERVIEW = { macro: null, watchlist: [], latest_run: null };

function formatTime(value) {
  if (!value) return '尚未更新';
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString('zh-CN', { hour12: false });
}

function confidenceTone(value) {
  if (Number(value) >= 75) return 'good';
  if (Number(value) >= 50) return 'warn';
  return 'risk';
}

function impactTone(direction) {
  if (direction === '正面') return 'positive';
  if (direction === '负面') return 'negative';
  return 'neutral';
}

function MacroFactGroup({ country, label, observations, impacts }) {
  const facts = observations.filter(item => item.country === country);
  const impactByMetric = new Map(
    impacts
      .filter(item => item.country === country)
      .map(item => [item.metric, item]),
  );

  return (
    <section className="macro-country" aria-label={`${label}关键经济数据`}>
      <div className="macro-country-title">
        <strong>{label}</strong>
        <span>{facts.length} 项指标</span>
      </div>
      <div className="macro-facts">
        {facts.map(item => {
          const impact = impactByMetric.get(item.metric);
          const direction = ['正面', '负面', '中性'].includes(impact?.direction)
            ? impact.direction
            : '待更新';
          return (
            <article key={`${item.country}-${item.metric}`}>
              <span>{item.metric}</span>
              <strong>{item.value}{item.unit || ''}</strong>
              <small>
                {item.date}
                {item.forecast != null ? ` · 预期 ${item.forecast}` : ''}
                {item.previous != null ? ` · 前值 ${item.previous}` : ''}
              </small>
              <div className="macro-next-release">
                下次公布：{item.next_release_at || item.next_release_date || '待公布'}
                {item.next_release_at ? '（北京时间）' : ''}
              </div>
              <div className={`macro-impact macro-impact-${impactTone(direction)}`}>
                <b>{direction}</b>
                <p>{impact?.summary || '等待下次信息情报更新后生成影响判断。'}</p>
              </div>
            </article>
          );
        })}
        {facts.length === 0 && <div className="intel-muted">暂无有效数据</div>}
      </div>
    </section>
  );
}

function MacroPanel({ report }) {
  if (!report) {
    return <div className="card intel-empty">暂无宏观判断，请点击“更新信息情报”生成首份综合分析。</div>;
  }
  const failed = (report.source_health || []).filter(item => item.status !== 'success');
  return (
    <div className="intel-stack">
      <section className="card intel-hero">
        <div>
          <div className="intel-eyebrow">AI 综合判断 · {report.market_regime || '待判断'}</div>
          <h2>{report.headline || '宏观环境暂无明确变化'}</h2>
          <div className="intel-summary-grid">
            <div><span>中国</span><p>{report.china_summary || '暂无有效结论'}</p></div>
            <div><span>美国</span><p>{report.us_summary || '暂无有效结论'}</p></div>
          </div>
        </div>
        <div className={`intel-confidence ${confidenceTone(report.confidence)}`}>
          <strong>{report.confidence ?? 0}</strong><span>置信度</span>
        </div>
      </section>

      {failed.length > 0 && (
        <div className="intel-source-warning">
          当前为部分数据判断：{failed.map(item => item.metric || item.source).join('、')}未成功更新，置信度已自动降低。
        </div>
      )}

      <div className="intel-two-columns">
        <section className="card intel-section">
          <div className="intel-section-title"><span>跨市场传导</span><small>从事件到资产影响</small></div>
          {(report.transmission_paths || []).length === 0 && <div className="intel-muted">暂无显著传导链</div>}
          {(report.transmission_paths || []).map((path, index) => (
            <div className="transmission-path" key={`${path.cause}-${index}`}>
              <div className="transmission-index">{index + 1}</div>
              <div>
                <strong>{path.cause}</strong>
                <p>{path.channel}</p>
                <div className="intel-tags">
                  {(path.assets || []).map(asset => <span key={asset}>{asset}</span>)}
                  {path.direction && <span className="accent">{path.direction}</span>}
                  {path.horizon && <span>{path.horizon}</span>}
                </div>
              </div>
            </div>
          ))}
        </section>

        <section className="card intel-section">
          <div className="intel-section-title"><span>主要资产影响</span><small>A 股为核心</small></div>
          <div className="asset-grid">
            {Object.entries(report.asset_impacts || {}).map(([asset, impact]) => (
              <div key={asset}><span>{asset}</span><strong>{impact}</strong></div>
            ))}
          </div>
          {report.portfolio_relevance && <p className="intel-callout"><b>持仓关联：</b>{report.portfolio_relevance}</p>}
          {report.watchlist_relevance && <p className="intel-callout"><b>关注股关联：</b>{report.watchlist_relevance}</p>}
        </section>
      </div>

      <div className="intel-two-columns">
        <section className="card intel-section">
          <div className="intel-section-title"><span>关键经济数据</span><small>实际 / 预期 / 前值</small></div>
          <div className="macro-country-grid">
            <MacroFactGroup
              country="CN"
              label="中国"
              observations={report.observations || []}
              impacts={report.economic_data_impacts || []}
            />
            <MacroFactGroup
              country="US"
              label="美国"
              observations={report.observations || []}
              impacts={report.economic_data_impacts || []}
            />
          </div>
        </section>
        <section className="card intel-section">
          <div className="intel-section-title"><span>重要信息</span><small>仅展示高相关事实</small></div>
          <div className="intel-news-list">
            {(report.news || []).slice(0, 8).map((item, index) => (
              <article key={`${item.title}-${index}`}>
                <strong>{item.title}</strong>
                <span>{item.source}{item.time ? ` · ${item.time}` : ''}</span>
              </article>
            ))}
            {(report.news || []).length === 0 && <div className="intel-muted">本轮暂无重要新闻</div>}
          </div>
        </section>
      </div>
    </div>
  );
}

function WatchDetail({ item, onClose }) {
  const report = item.report || {};
  const closeRef = useRef(null);
  useEffect(() => {
    closeRef.current?.focus();
    const closeOnEscape = event => event.key === 'Escape' && onClose();
    document.addEventListener('keydown', closeOnEscape);
    return () => document.removeEventListener('keydown', closeOnEscape);
  }, [onClose]);
  return (
    <div className="intel-modal-backdrop" onMouseDown={event => event.target === event.currentTarget && onClose()}>
      <section className="intel-modal" role="dialog" aria-modal="true" aria-labelledby="watch-detail-title">
        <button ref={closeRef} className="intel-modal-close" onClick={onClose} aria-label="关闭详情">×</button>
        <div className="intel-eyebrow">{item.code} · 新闻影响详情</div>
        <h2 id="watch-detail-title">{item.name}</h2>
        <div className="watch-verdict">
          <span className={`direction direction-${report.direction || '中性'}`}>{report.direction || '待判断'}</span>
          <strong>{report.headline || '尚无分析结果'}</strong>
          <small>{report.strength || '-'}影响 · {report.horizon || '-'} · 置信度 {report.confidence ?? 0}</small>
        </div>
        <div className="detail-grid">
          <div><h3>今日新增</h3><p>{report.today_summary || '今日暂无新增有效信息'}</p></div>
          <div><h3>滚动 7 天判断</h3><p>{report.rolling_7d_summary || '暂无滚动判断'}</p></div>
          <div><h3>影响依据</h3><ul>{(report.reasons || []).map(reason => <li key={reason}>{reason}</li>)}</ul></div>
          <div><h3>风险与验证</h3><ul>{[...(report.risks || []), ...(report.watch_conditions || [])].map(text => <li key={text}>{text}</li>)}</ul></div>
        </div>
        <h3 className="detail-subtitle">关联信息</h3>
        <div className="intel-news-list">
          {(report.events || []).map(event => (
            <article key={event.fingerprint || event.title}><strong>{event.title}</strong><span>{event.source} · {event.published_at}</span></article>
          ))}
        </div>
      </section>
    </div>
  );
}

function WatchPanel({ items, onReload }) {
  const [query, setQuery] = useState('');
  const [suggestions, setSuggestions] = useState([]);
  const [selected, setSelected] = useState(null);
  const [message, setMessage] = useState('');

  const search = async value => {
    setQuery(value);
    if (!value.trim()) return setSuggestions([]);
    const result = await apiFetch(`/api/stock/search?q=${encodeURIComponent(value)}`);
    setSuggestions((result || []).slice(0, 6));
  };
  const add = async stock => {
    try {
      await apiRequest('/api/intelligence/watchlist', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: stock.code.replace(/^(sh|sz|bj)/i, ''), name: stock.name }),
      });
      setQuery(''); setSuggestions([]); setMessage('已加入特别关注，下次更新会生成新闻影响分析。');
      onReload();
    } catch (error) { setMessage(error.message); }
  };
  const remove = async code => {
    await apiRequest(`/api/intelligence/watchlist/${code}`, { method: 'DELETE' });
    onReload();
  };

  return (
    <div className="intel-stack">
      <section className="card watch-toolbar">
        <div><strong>特别关注</strong><p>最多 10 只；仅评估新闻对短期股价的影响，不输出买卖建议。</p></div>
        <div className="watch-search">
          <label htmlFor="watch-stock-query">添加股票</label>
          <input id="watch-stock-query" value={query} onChange={event => search(event.target.value)} placeholder="输入代码或名称" />
          {suggestions.length > 0 && <div className="watch-suggestions">
            {suggestions.map(stock => <button key={stock.code} onClick={() => add(stock)}><span>{stock.name}</span><code>{stock.code}</code></button>)}
          </div>}
        </div>
      </section>
      {message && <div className="intel-inline-message">{message}</div>}
      <div className="watch-grid">
        {items.map(item => {
          const report = item.report;
          return <article className="card watch-card" key={item.code}>
            <div className="watch-card-head"><div><h3>{item.name}</h3><span>{item.code}</span></div>
              <button className="watch-remove" onClick={() => remove(item.code)} aria-label={`取消关注 ${item.name}`}>取消关注</button></div>
            {report ? <>
              <div className="watch-card-verdict"><span className={`direction direction-${report.direction || '中性'}`}>{report.direction || '待判断'}</span><strong>{report.headline}</strong></div>
              <p>{report.today_summary || report.rolling_7d_summary}</p>
              <div className="watch-metrics"><span>影响 {report.strength || '-'}</span><span>{report.horizon || '-'}</span><span>置信度 {report.confidence ?? 0}</span><span>{report.pricing_state || '待定价'}</span></div>
            </> : <div className="intel-muted">已关注，等待下一次信息更新。</div>}
            <div className="watch-card-foot"><small>更新于 {formatTime(item.report_created_at)}</small><button onClick={() => setSelected(item)} disabled={!report}>查看影响详情 →</button></div>
          </article>;
        })}
      </div>
      {items.length === 0 && <div className="card intel-empty">还没有特别关注股票，可通过上方搜索添加。</div>}
      {selected && <WatchDetail item={selected} onClose={() => setSelected(null)} />}
    </div>
  );
}

export default function News() {
  const [overview, setOverview] = useState(EMPTY_OVERVIEW);
  const [tab, setTab] = useState('macro');
  const [loading, setLoading] = useState(true);
  const [run, setRun] = useState(null);

  const loadOverview = useCallback(async () => {
    const data = await apiFetch('/api/intelligence/overview');
    if (data) {
      setOverview(data);
      if (data.latest_run?.status === 'running' || data.latest_run?.status === 'queued') setRun(data.latest_run);
    }
    setLoading(false);
  }, []);

  useEffect(() => { loadOverview(); }, [loadOverview]);

  const startUpdate = async () => {
    try {
      const started = await apiRequest('/api/intelligence/update/start', { method: 'POST' });
      setRun(started);
      let latest = started;
      for (let attempt = 0; attempt < 240 && ['queued', 'running'].includes(latest.status); attempt += 1) {
        latest = await apiRequest(`/api/intelligence/update/${started.run_id}`);
        setRun(latest);
        if (!['queued', 'running'].includes(latest.status)) break;
        await new Promise(resolve => setTimeout(resolve, 1000));
      }
      await loadOverview();
    } catch (error) {
      setRun({ status: 'failed', stage: '更新失败', progress: 100, error: error.message });
    }
  };

  const running = run && ['queued', 'running'].includes(run.status);
  return (
    <main className="intel-page">
      <header className="intel-header">
        <div><h1>信息总览</h1><p>把宏观数据、政策新闻与关注股事件整理成可验证的判断。</p></div>
        <button className="intel-update-button" onClick={startUpdate} disabled={running}>{running ? '更新中…' : '更新信息情报'}</button>
      </header>

      {(run || loading) && <div className="card intel-progress" role="status" aria-live="polite">
        <div><strong>{loading && !run ? '正在读取最近结果' : run.stage}</strong><span>{run?.error || (run ? `${run.progress || 0}%` : '')}</span></div>
        <div className="intel-progress-track"><i style={{ width: `${run?.progress || (loading ? 8 : 0)}%` }} /></div>
      </div>}

      <nav className="intel-tabs" aria-label="信息总览分类">
        <button className={tab === 'macro' ? 'active' : ''} onClick={() => setTab('macro')}>宏观判断</button>
        <button className={tab === 'watch' ? 'active' : ''} onClick={() => setTab('watch')}>特别关注 <span>{overview.watchlist.length}</span></button>
        <small>最近更新：{formatTime(overview.macro_created_at)}</small>
      </nav>

      {tab === 'macro' ? <MacroPanel report={overview.macro} /> : <WatchPanel items={overview.watchlist} onReload={loadOverview} />}
    </main>
  );
}
