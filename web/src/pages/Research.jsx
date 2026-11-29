import React, { useCallback, useEffect, useRef, useState } from 'react';
import KlineChart from '../components/KlineChart';
import AiResearchReport from '../components/research/AiResearchReport';
import BrickChart from '../components/research/BrickChart';
import WatchToggleButton from '../components/WatchToggleButton';
import '../components/research/research.css';
import { apiFetch, apiRequest } from '../api';

const KLINE_PERIODS = {
  日线: { period: 'day', days: 500 },
  周线: { period: 'week', days: 104 },
  月线: { period: 'month', days: 48 },
};

async function fetchKline(code, label) {
  const { period, days } = KLINE_PERIODS[label];
  const prices = await apiFetch(`/api/stock/kline/${code}?days=${days}&period=${period}`);
  if (!prices?.length) throw new Error(`暂无可用的${label}数据`);
  return prices;
}
const STAGE_LABELS = {
  snapshot: '整理行情、财务与外部事实',
  quality_gate: '执行严格数据质量门槛',
  z_ge: '计算 Z 哥指标',
  analyzers: '并行研判技术面、基本面、行业与新闻',
  decision: '生成多周期综合决策',
  persist: '保存研报与有效期',
  complete: '分析完成',
};

export default function Research() {
  const [query, setQuery] = useState('');
  const [suggestions, setSuggestions] = useState([]);
  const [selectedCode, setSelectedCode] = useState('');
  const [klineData, setKlineData] = useState([]);
  const [stockInfo, setStockInfo] = useState(null);
  const [zgData, setZgData] = useState(null);
  const [report, setReport] = useState(null);
  const [job, setJob] = useState(null);
  const [loading, setLoading] = useState(false);
  const [aiLoading, setAiLoading] = useState(false);
  const [error, setError] = useState('');
  const [kPeriod, setKPeriod] = useState('日线');
  const [subIndicator, setSubIndicator] = useState('macd');
  const [showZgLines, setShowZgLines] = useState(true);
  const [showBrick, setShowBrick] = useState(true);
  const searchRef = useRef(null);
  const pollTokenRef = useRef(0);
  const timerRef = useRef(null);

  const cancelPolling = useCallback(() => {
    pollTokenRef.current += 1;
    if (timerRef.current) clearTimeout(timerRef.current);
    timerRef.current = null;
  }, []);

  useEffect(() => () => cancelPolling(), [cancelPolling]);

  useEffect(() => {
    const handler = event => {
      if (searchRef.current && !searchRef.current.contains(event.target)) setSuggestions([]);
    };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, []);

  const searchStocks = useCallback(async value => {
    if (!value.trim()) {
      setSuggestions([]);
      return;
    }
    const result = await apiFetch(`/api/stock/search?q=${encodeURIComponent(value)}`);
    setSuggestions(result?.slice(0, 8) || []);
  }, []);

  const resolveCode = useCallback(async value => {
    const clean = value.trim().replace(/^(sh|sz|bj)/i, '');
    if (/^\d{6}$/.test(clean)) return clean;
    const result = await apiFetch(`/api/stock/search?q=${encodeURIComponent(value.trim())}`);
    return result?.[0]?.code?.replace(/^(sh|sz|bj)/i, '') || '';
  }, []);

  const loadStock = useCallback(async code => {
    setLoading(true);
    setError('');
    cancelPolling();
    setJob(null);
    try {
      const [prices, fundamentals, zg, currentReport] = await Promise.all([
        fetchKline(code, kPeriod),
        apiFetch(`/api/stock/fundamentals/${code}`),
        apiFetch(`/api/zg/${code}`),
        apiRequest(`/api/research/ai/${code}/current`).catch(() => null),
      ]);
      setSelectedCode(code);
      setKlineData(prices);
      setStockInfo(fundamentals || null);
      setZgData(zg?.error ? null : zg);
      setReport(currentReport);
      setSuggestions([]);
    } catch (requestError) {
      setError(requestError.message || '股票数据加载失败');
    } finally {
      setLoading(false);
    }
  }, [cancelPolling, kPeriod]);

  const doResearch = useCallback(async () => {
    if (loading || !query.trim()) return;
    const code = await resolveCode(query);
    if (!code) {
      setError('未找到该股票');
      return;
    }
    setQuery(code);
    await loadStock(code);
  }, [loadStock, loading, query, resolveCode]);

  const changeKPeriod = async label => {
    if (loading || label === kPeriod) return;
    setLoading(true);
    setError('');
    try {
      setKlineData(await fetchKline(selectedCode, label));
      setKPeriod(label);
    } catch (requestError) {
      setError(requestError.message || 'K 线数据加载失败');
    } finally {
      setLoading(false);
    }
  };

  const waitOneSecond = () => new Promise(resolve => {
    timerRef.current = setTimeout(resolve, 1000);
  });

  const runAiResearch = useCallback(async () => {
    if (!selectedCode) return;
    cancelPolling();
    const token = pollTokenRef.current;
    setAiLoading(true);
    setError('');
    setReport(null);
    try {
      const started = await apiRequest(`/api/research/ai/${selectedCode}/start`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ risk_profile: 'balanced' }),
      });
      setJob({ ...started, stage: 'snapshot', progress: 0 });
      for (let attempt = 0; attempt < 180; attempt += 1) {
        await waitOneSecond();
        if (pollTokenRef.current !== token) return;
        const latest = await apiRequest(`/api/research/ai/jobs/${started.job_id}`);
        setJob(latest);
        if (latest.status === 'complete') {
          const current = await apiRequest(`/api/research/ai/${selectedCode}/current`);
          setReport(current);
          return;
        }
        if (latest.status === 'blocked' || latest.status === 'failed') {
          throw new Error(latest.error || '本次分析未通过严格质量门槛');
        }
      }
      throw new Error('AI 分析超时，请稍后重试');
    } catch (requestError) {
      if (pollTokenRef.current === token) setError(requestError.message || 'AI 分析失败');
    } finally {
      if (pollTokenRef.current === token) setAiLoading(false);
    }
  }, [cancelPolling, selectedCode]);

  const lastBar = klineData[klineData.length - 1];
  const dailyChart = kPeriod === '日线';

  return (
    <div className="research-page">
      <div className="card research-toolbar" ref={searchRef}>
        <label htmlFor="stock-research-query">
          股票代码或名称
          <div className="research-search">
            <input
              id="stock-research-query"
              className="form-input"
              value={query}
              placeholder="例如 600519 或 贵州茅台"
              onChange={event => {
                setQuery(event.target.value);
                searchStocks(event.target.value);
              }}
              onKeyDown={event => event.key === 'Enter' && doResearch()}
            />
            {suggestions.length > 0 && (
              <div className="research-suggestions">
                {suggestions.map(item => (
                  <button
                    key={item.code}
                    type="button"
                    disabled={loading}
                    onClick={() => {
                      const code = item.code.replace(/^(sh|sz|bj)/i, '');
                      setQuery(code);
                      loadStock(code);
                    }}
                  >
                    <span>{item.name}</span><code>{item.code}</code>
                  </button>
                ))}
              </div>
            )}
          </div>
        </label>
        <button className="btn" type="button" disabled={loading} onClick={doResearch}>
          {loading ? '加载中…' : '查看个股'}
        </button>
        {selectedCode && <WatchToggleButton code={selectedCode} name={stockInfo?.name} />}
      </div>

      {error && <div className="research-error" role="alert">{error}</div>}

      <div className="research-layout">
        <section className="card research-chart-card" aria-label="K 线图部分">
          {selectedCode && klineData.length ? (
            <>
              <div className="research-card-head">
                <div>
                  <h2>{stockInfo?.name || selectedCode} · K 线</h2>
                  <code>{selectedCode}</code>
                </div>
                <div className="research-controls">
                  {Object.keys(KLINE_PERIODS).map(period => (
                    <button key={period} type="button" disabled={loading} aria-pressed={kPeriod === period}
                      className={kPeriod === period ? 'is-active' : ''} onClick={() => changeKPeriod(period)}>{period}</button>
                  ))}
                  <button type="button" onClick={() => setSubIndicator(value => value === 'macd' ? 'kdj' : 'macd')}>{subIndicator.toUpperCase()}</button>
                  {dailyChart && (
                    <>
                      <button type="button" className={showZgLines ? 'is-active' : ''} onClick={() => setShowZgLines(value => !value)}>黄白线</button>
                      <button type="button" className={showBrick ? 'is-active' : ''} onClick={() => setShowBrick(value => !value)}>砖型图</button>
                    </>
                  )}
                </div>
              </div>
              <KlineChart
                data={klineData}
                height={520}
                subIndicator={subIndicator}
                maMode={dailyChart && showZgLines ? 'zg' : 'ma'}
                zgSeries={dailyChart ? zgData?.chart : null}
                showZgLines={dailyChart && showZgLines}
              />
              {dailyChart && showBrick && <BrickChart data={zgData?.chart?.brick || []} />}
              {lastBar && (
                <div className="research-ohlc">
                  <span>开 {lastBar.open?.toFixed(2)}</span>
                  <span>高 {lastBar.high?.toFixed(2)}</span>
                  <span>低 {lastBar.low?.toFixed(2)}</span>
                  <strong>收 {lastBar.close?.toFixed(2)}</strong>
                  <span>量 {(lastBar.volume / 10000)?.toFixed(0)} 万</span>
                </div>
              )}
            </>
          ) : (
            <div className="research-placeholder">选择一只股票后展示现有 K 线、权威黄白线和砖型图</div>
          )}
        </section>

        <section className="card research-report-card" aria-label="AI 研报部分">
          {report ? (
            <>
              <AiResearchReport report={report} />
              <button className="btn" type="button" disabled={aiLoading} onClick={runAiResearch} style={{ width: '100%', marginTop: 16 }}>根据最新事件重新分析</button>
            </>
          ) : aiLoading || job ? (
            <div className="research-job" aria-live="polite">
              <h2>AI 正在进行综合研判</h2>
              <p>{STAGE_LABELS[job?.stage] || '准备分析'}</p>
              <progress max="100" value={job?.progress || 0} />
              <strong>{job?.progress || 0}%</strong>
            </div>
          ) : (
            <div className="research-placeholder">
              <div>
                <h2>AI 综合研报</h2>
                <p>技术面、基本面、行业宏观、新闻事件与 Z 哥指标多方研判。</p>
                <button className="btn" type="button" disabled={!selectedCode} onClick={runAiResearch} style={{ marginTop: 16 }}>开始 AI 分析</button>
              </div>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
