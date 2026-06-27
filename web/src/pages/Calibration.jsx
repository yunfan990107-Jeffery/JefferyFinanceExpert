import React, { useState, useEffect } from 'react';
import { apiFetch } from '../api';

export default function Calibration() {
  const [summary, setSummary] = useState({ avg_brier: 0.18, count: 24, accuracy: 71 });
  const [biasByTarget, setBiasByTarget] = useState([
    { target: '贵州茅台', count: 8, accuracy: 87.5, bias: '偏保守' },
    { target: '宁德时代', count: 6, accuracy: 66.7, bias: '轻微过度自信' },
    { target: '中芯国际', count: 5, accuracy: 40.0, bias: '严重过度自信' },
    { target: '比亚迪', count: 5, accuracy: 80.0, bias: '良好' },
  ]);

  useEffect(() => {
    (async () => {
      const calData = await apiFetch('/api/calibration/summary');
      if (calData) {
        setSummary(prev => ({
          avg_brier: calData.avg_brier ?? prev.avg_brier,
          count: calData.count ?? prev.count,
          accuracy: calData.accuracy ?? prev.accuracy,
        }));
        if (calData.bias_by_target?.length) setBiasByTarget(calData.bias_by_target);
      }
    })();
  }, []);

  const biasColor = (b) => {
    if (!b) return 'var(--muted)';
    if (b.includes('严重')) return 'var(--down)';
    if (b.includes('过度')) return 'var(--warning)';
    return 'var(--up)';
  };

  return (
    <div>
      <div className="page-header">
        <h2>校准报告</h2>
        <span style={{ fontSize: 12, color: 'var(--muted)', fontFamily: 'var(--font-mono)' }}>2026年6月</span>
      </div>

      {/* Metrics cards */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 12, marginBottom: 16 }}>
        <div className="card" style={{ textAlign: 'center' }}>
          <div style={{ fontSize: 10, color: 'var(--muted)', marginBottom: 4 }}>月度 Brier Score</div>
          <div style={{ fontSize: 28, fontFamily: 'var(--font-mono)', fontWeight: 700, color: 'var(--primary)' }}>
            {summary.avg_brier ?? '—'}
          </div>
          <div style={{ fontSize: 10, color: 'var(--up)', marginTop: 4 }}>较上月 -0.01</div>
        </div>
        <div className="card" style={{ textAlign: 'center' }}>
          <div style={{ fontSize: 10, color: 'var(--muted)', marginBottom: 4 }}>过度自信检测</div>
          <div style={{ fontSize: 17, color: 'var(--warning)', fontWeight: 600, marginTop: 6 }}>轻微过度自信</div>
          <div style={{ fontSize: 10, color: 'var(--warning)', marginTop: 4, background: 'var(--warning-dim)', padding: '2px 8px', borderRadius: 3, display: 'inline-block' }}>80%+区间偏高</div>
        </div>
        <div className="card" style={{ textAlign: 'center' }}>
          <div style={{ fontSize: 10, color: 'var(--muted)', marginBottom: 4 }}>总判断数 / 准确率</div>
          <div style={{ fontSize: 28, fontFamily: 'var(--font-mono)', fontWeight: 700 }}>
            {summary.count} <span style={{ fontSize: 14, color: 'var(--muted)' }}>/</span> <span style={{ color: 'var(--up)' }}>{summary.accuracy}%</span>
          </div>
        </div>
      </div>

      {/* Bias breakdown table */}
      <div className="card">
        <div className="card-title">按标的偏差分析</div>
        <table style={{ width: '100%', fontSize: 12 }}>
          <thead>
            <tr style={{ color: 'var(--muted)', textAlign: 'left' }}>
              <th style={{ padding: '6px 8px' }}>标的</th>
              <th style={{ padding: '6px 8px' }}>判断数</th>
              <th style={{ padding: '6px 8px' }}>准确率</th>
              <th style={{ padding: '6px 8px' }}>偏差</th>
            </tr>
          </thead>
          <tbody>
            {biasByTarget.map((item, i) => (
              <tr key={i} style={{ borderBottom: '1px solid rgba(37,42,54,0.06)' }}>
                <td style={{ padding: '6px 8px', fontWeight: 600 }}>{item.target}</td>
                <td style={{ padding: '6px 8px', fontFamily: 'var(--font-mono)', fontSize: 11 }}>{item.count}</td>
                <td style={{ padding: '6px 8px', fontFamily: 'var(--font-mono)', fontSize: 11, color: item.accuracy >= 70 ? 'var(--up)' : item.accuracy < 50 ? 'var(--down)' : 'var(--text)' }}>
                  {item.accuracy}%
                </td>
                <td style={{ padding: '6px 8px', fontFamily: 'var(--font-mono)', fontSize: 11, color: biasColor(item.bias) }}>{item.bias}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
