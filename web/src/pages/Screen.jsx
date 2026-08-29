import React, { useEffect, useMemo, useRef, useState } from 'react';
import { apiFetch } from '../api';
import StockSignalCard from '../components/screen/StockSignalCard';
import StockSignalModal from '../components/screen/StockSignalModal';
import '../components/screen/screen.css';

export const SCREEN_RULES = ['B1', '红砖', 'B1宽松', 'B2', '单针', '双上五'];
const PAGE_SIZE = 15;

export default function Screen() {
  const [rules, setRules] = useState(() => Object.fromEntries(SCREEN_RULES.map(rule => [rule, false])));
  const [results, setResults] = useState(null);
  const [loading, setLoading] = useState(false);
  const [page, setPage] = useState(1);
  const [previews, setPreviews] = useState({});
  const [previewLoading, setPreviewLoading] = useState(false);
  const [modal, setModal] = useState(null);
  const [selectedIndustries, setSelectedIndustries] = useState([]);
  const [industryQuery, setIndustryQuery] = useState('');
  const [allIndustries, setAllIndustries] = useState([]);
  const [showIndustryDrop, setShowIndustryDrop] = useState(false);
  const dropRef = useRef(null);

  useEffect(() => {
    apiFetch('/api/stock/industries').then(data => data && setAllIndustries(data));
    const closeOnOutsideClick = event => {
      if (dropRef.current && !dropRef.current.contains(event.target)) setShowIndustryDrop(false);
    };
    document.addEventListener('mousedown', closeOnOutsideClick);
    return () => document.removeEventListener('mousedown', closeOnOutsideClick);
  }, []);

  const activeRules = SCREEN_RULES.filter(rule => rules[rule]);
  const totalPages = results ? Math.max(1, Math.ceil(results.length / PAGE_SIZE)) : 1;
  const pageResults = useMemo(
    () => results?.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE) || [],
    [results, page],
  );
  const pageCodeKey = pageResults.map(stock => stock.code).join(',');
  const filteredIndustries = allIndustries
    .filter(industry => !selectedIndustries.includes(industry) && industry.includes(industryQuery))
    .slice(0, 10);

  useEffect(() => {
    const codes = pageCodeKey ? pageCodeKey.split(',') : [];
    const missing = codes.filter(code => !previews[code]);
    if (!missing.length) return undefined;

    let cancelled = false;
    setPreviewLoading(true);
    apiFetch('/api/screen/previews', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ codes: missing }),
    }).then(data => {
      if (!cancelled && data) setPreviews(current => ({ ...current, ...data }));
    }).finally(() => {
      if (!cancelled) setPreviewLoading(false);
    });
    return () => { cancelled = true; };
  }, [pageCodeKey]);

  const doSearch = async () => {
    if (!activeRules.length) return;
    setLoading(true);
    setModal(null);
    const response = await apiFetch('/api/screen', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rules: activeRules }),
    });
    let filtered = response || [];
    if (selectedIndustries.length) {
      filtered = filtered.filter(stock => selectedIndustries.includes(stock.industry));
    }
    setPreviews({});
    setResults(filtered);
    setPage(1);
    setLoading(false);
  };

  const openDetail = async stock => {
    const cachedDetail = previews[stock.code]?.error ? null : previews[stock.code];
    setModal({ stock, detail: cachedDetail, klineData: null, zgData: null, loading: true, error: '' });
    const [klineData, zgData, previewResult] = await Promise.all([
      apiFetch(`/api/stock/kline/${stock.code}?days=120`),
      apiFetch(`/api/zg/${stock.code}`),
      cachedDetail
        ? Promise.resolve({ [stock.code]: cachedDetail })
        : apiFetch('/api/screen/previews', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ codes: [stock.code] }),
        }),
    ]);
    const detail = previewResult?.[stock.code];
    if (detail && !detail.error) setPreviews(current => ({ ...current, [stock.code]: detail }));
    setModal(current => {
      if (!current || current.stock.code !== stock.code) return current;
      const error = !detail || detail.error
        ? '技术指标数据不足，暂时无法展示完整详情。'
        : !klineData?.length
          ? 'K 线数据加载失败，请稍后重试。'
          : '';
      return { ...current, detail: detail?.error ? null : detail, klineData, zgData, loading: false, error };
    });
  };

  return (
    <div className="screen-page">
      <aside className="screen-sidebar" aria-label="选股条件">
        <div className="card screen-filter-card">
          <div className="card-title">行业过滤</div>
          <div ref={dropRef} className="screen-industry-select">
            <div className="screen-industry-input" onClick={() => setShowIndustryDrop(true)}>
              {selectedIndustries.map(industry => (
                <span key={industry} className="screen-industry-tag">
                  {industry}
                  <button
                    type="button"
                    aria-label={`移除${industry}`}
                    onClick={event => {
                      event.stopPropagation();
                      setSelectedIndustries(current => current.filter(item => item !== industry));
                    }}
                  >×</button>
                </span>
              ))}
              <label className="sr-only" htmlFor="screen-industry-query">搜索行业</label>
              <input
                id="screen-industry-query"
                value={industryQuery}
                onChange={event => { setIndustryQuery(event.target.value); setShowIndustryDrop(true); }}
                onFocus={() => setShowIndustryDrop(true)}
                placeholder={selectedIndustries.length ? '' : '搜索行业…'}
              />
            </div>
            {showIndustryDrop && filteredIndustries.length > 0 && (
              <div className="screen-industry-dropdown">
                {filteredIndustries.map(industry => (
                  <button
                    type="button"
                    key={industry}
                    onClick={() => {
                      setSelectedIndustries(current => [...current, industry]);
                      setIndustryQuery('');
                      setShowIndustryDrop(false);
                    }}
                  >{industry}</button>
                ))}
              </div>
            )}
          </div>
        </div>

        <div className="card screen-filter-card">
          <div className="card-title">过滤规则</div>
          <div className="screen-rule-list">
            {SCREEN_RULES.map(rule => (
              <label key={rule}>
                <input type="checkbox" checked={rules[rule]} onChange={() => setRules(current => ({ ...current, [rule]: !current[rule] }))} />
                <span>{rule}</span>
              </label>
            ))}
          </div>
        </div>

        <button className="btn screen-search-button" type="button" onClick={doSearch} disabled={loading || !activeRules.length}>
          {loading ? '检索中…' : '开始检索'}
        </button>
      </aside>

      <main className="screen-results">
        {results && (
          <>
            <div className="screen-result-toolbar" aria-live="polite">
              <div><strong>筛选结果</strong><span>共 {results.length} 只 · 第 {page}/{totalPages} 页</span></div>
              <span>{previewLoading ? '正在生成当前页指标…' : '当前页指标已加载'}</span>
            </div>
            <div className="signal-card-grid">
              {pageResults.map((stock, index) => (
                <StockSignalCard
                  key={stock.code}
                  stock={stock}
                  detail={previews[stock.code]?.error ? null : previews[stock.code]}
                  rank={(page - 1) * PAGE_SIZE + index + 1}
                  onOpen={() => openDetail(stock)}
                />
              ))}
            </div>
            {totalPages > 1 && (
              <nav className="screen-pagination" aria-label="选股结果分页">
                <button type="button" onClick={() => setPage(current => Math.max(1, current - 1))} disabled={page <= 1}>上一页</button>
                <span>{page} / {totalPages}</span>
                <button type="button" onClick={() => setPage(current => Math.min(totalPages, current + 1))} disabled={page >= totalPages}>下一页</button>
              </nav>
            )}
          </>
        )}
        {!results && !loading && (
          <div className="screen-empty">
            <strong>选择筛选规则开始检索</strong>
            <span>结果将以信号卡片呈现，点击卡片可查看完整技术详情。</span>
          </div>
        )}
      </main>

      {modal && (
        <StockSignalModal
          {...modal}
          onClose={() => setModal(null)}
        />
      )}
    </div>
  );
}
