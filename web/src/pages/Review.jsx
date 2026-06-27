import React, { useState, useEffect, useRef } from 'react';
import Chart from 'chart.js/auto';
import { apiFetch } from '../api';

function BrierChart() {
  const canvasRef = useRef(null);
  const chartRef = useRef(null);

  useEffect(() => {
    if (!canvasRef.current) return;
    if (chartRef.current) chartRef.current.destroy();
    const ctx = canvasRef.current.getContext('2d');
    chartRef.current = new Chart(ctx, {
      type: 'bar',
      data: {
        labels: ['1月', '2月', '3月', '4月', '5月', '6月'],
        datasets: [{
          data: [0.28, 0.24, 0.22, 0.20, 0.19, 0.18],
          backgroundColor: (ctx) => {
            const v = ctx.raw;
            return v <= 0.2 ? 'rgba(16,185,129,0.5)' : v <= 0.25 ? 'rgba(79,107,255,0.5)' : 'rgba(239,68,68,0.35)';
          },
          borderRadius: 5,
          barThickness: 30,
        }],
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: {
          x: { grid: { display: false }, ticks: { color: '#8892A8', font: { size: 11 } } },
          y: { min: 0, max: 0.4, grid: { color: 'rgba(99,130,255,0.06)' }, ticks: { color: '#8892A8', font: { size: 11, family: 'JetBrains Mono' } } },
        },
      },
    });
    return () => { if (chartRef.current) chartRef.current.destroy(); };
  }, []);

  return <canvas ref={canvasRef} />;
}

export default function Review() {
  const [dueJudgments, setDueJudgments] = useState([
    { target: '贵州茅台', direction: '看涨', confidence: 75, verify_date: '2026-06-24' },
    { target: '比亚迪', direction: '看涨', confidence: 70, verify_date: '2026-06-23' },
    { target: '中芯国际', direction: '看涨', confidence: 85, verify_date: '2026-06-22' },
  ]);
  const [calibration, setCalibration] = useState({ avg_brier: 0.18, count: 24 });

  useEffect(() => {
    (async () => {
      const [dueData, calData] = await Promise.all([
        apiFetch('/api/judgments/due'),
        apiFetch('/api/calibration/summary'),
      ]);
      if (dueData?.length) setDueJudgments(dueData);
      if (calData?.avg_brier !== undefined) setCalibration(calData);
    })();
  }, []);

  return (
    <div>
      <div className="page-header">
        <h2>复盘中心</h2>
        <div className="page-header-actions">
          <button className="btn" style={{ background: 'var(--primary)', color: '#fff', border: 'none', padding: '8px 20px', borderRadius: 4, fontSize: 12, cursor: 'pointer' }}>开始复盘</button>
        </div>
      </div>

      {/* Due judgments table */}
      <div className="card" style={{ marginBottom: 16 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
          <span className="card-title" style={{ margin: 0 }}>到期判断</span>
          <span style={{ fontSize: 12, color: 'var(--primary)', fontFamily: 'var(--font-mono)', fontWeight: 600 }}>
            {dueJudgments.length} 条待复盘
          </span>
        </div>
        <table style={{ width: '100%', fontSize: 12 }}>
          <thead>
            <tr style={{ color: 'var(--muted)', textAlign: 'left' }}>
              <th style={{ padding: '6px 8px' }}>标的</th>
              <th style={{ padding: '6px 8px' }}>方向</th>
              <th style={{ padding: '6px 8px' }}>置信度</th>
              <th style={{ padding: '6px 8px' }}>到期日</th>
              <th style={{ padding: '6px 8px' }}>操作</th>
            </tr>
          </thead>
          <tbody>
            {dueJudgments.map((j, i) => (
              <tr key={i} style={{ borderBottom: '1px solid rgba(37,42,54,0.06)' }}>
                <td style={{ padding: '6px 8px', fontWeight: 600 }}>{j.target}</td>
                <td style={{ padding: '6px 8px' }}>
                  <span className={`tag ${j.direction === '看跌' ? 'tag-down' : 'tag-up'}`}>{j.direction}</span>
                </td>
                <td style={{ padding: '6px 8px', fontFamily: 'var(--font-mono)', fontSize: 11 }}>{j.confidence}%</td>
                <td style={{ padding: '6px 8px', fontFamily: 'var(--font-mono)', fontSize: 11 }}>{j.verify_date}</td>
                <td style={{ padding: '6px 8px' }}>
                  <button className="btn" style={{ padding: '4px 10px', fontSize: 11 }}>复盘</button>
                </td>
              </tr>
            ))}
            {dueJudgments.length === 0 && (
              <tr><td colSpan="5" style={{ textAlign: 'center', color: 'var(--muted)', padding: 20 }}>暂无到期判断</td></tr>
            )}
          </tbody>
        </table>
      </div>

      {/* Brier Score + AI Summary */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
        <div className="card">
          <div style={{ marginBottom: 8 }}>
            <span className="card-title" style={{ margin: 0 }}>Brier Score 趋势</span>
          </div>
          <div style={{ height: 200 }}><BrierChart /></div>
        </div>
        <div className="card">
          <div style={{ marginBottom: 8 }}>
            <span className="card-title" style={{ margin: 0 }}>AI 复盘总结</span>
          </div>
          <div style={{ padding: '12px 0', fontSize: 13, color: 'var(--text-secondary)', lineHeight: 1.8 }}>
            <p style={{ marginBottom: 12 }}>
              当前 Brier Score: <strong style={{ color: 'var(--primary)' }}>{calibration.avg_brier ?? '—'}</strong>
              （共 {calibration.count ?? 0} 条已校准判断）
            </p>
            <ul style={{ paddingLeft: 16 }}>
              <li style={{ marginBottom: 6 }}>对科技股方向判断准确率高（80%），但置信度偏高 → 轻微过度自信</li>
              <li style={{ marginBottom: 6 }}>消费类标的判断准确但时间窗口常偏早 → 建议拉长 horizon</li>
              <li>高置信度（80%+）判断的实际命中率为78% → 基本匹配，继续保持</li>
            </ul>
          </div>
        </div>
      </div>
    </div>
  );
}
