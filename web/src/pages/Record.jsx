import React, { useState, useCallback } from 'react';
import { apiFetch } from '../api';

export default function Record() {
  const [confidence, setConfidence] = useState(60);
  const [target, setTarget] = useState('');
  const [direction, setDirection] = useState('看涨');
  const [horizon, setHorizon] = useState('1周');
  const [basis, setBasis] = useState('');
  const [falsify, setFalsify] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [msg, setMsg] = useState('');

  const handleSubmit = useCallback(async () => {
    if (!target.trim()) { setMsg('请输入标的'); return; }
    setSubmitting(true); setMsg('');
    try {
      const resp = await fetch('/api/judgments', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ target, direction, confidence: Number(confidence), horizon, basis, falsify }),
      });
      const json = await resp.json();
      if (json.record_id) {
        setMsg('提交成功！');
        setTarget(''); setConfidence(60); setBasis(''); setFalsify('');
      } else {
        setMsg('提交失败: ' + (json.error || '未知错误'));
      }
    } catch (e) {
      setMsg('网络错误: ' + e.message);
    }
    setSubmitting(false);
  }, [target, direction, confidence, horizon, basis, falsify]);

  const handleClear = () => {
    setTarget(''); setDirection('看涨'); setHorizon('1周');
    setConfidence(60); setBasis(''); setFalsify(''); setMsg('');
  };

  return (
    <div>
      <div className="page-header"><h2>记判断</h2></div>
      <div className="card" style={{ maxWidth: 640 }}>
        <div style={{ marginBottom: 14 }}>
          <label style={{ fontSize: 11, color: 'var(--muted)', display: 'block', marginBottom: 4 }}>标的</label>
          <input className="form-input" placeholder="输入股票代码或名称" value={target}
            onChange={e => setTarget(e.target.value)} />
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
          <div style={{ marginBottom: 14 }}>
            <label style={{ fontSize: 11, color: 'var(--muted)', display: 'block', marginBottom: 4 }}>方向</label>
            <select className="form-input" value={direction} onChange={e => setDirection(e.target.value)}>
              <option>看涨</option><option>看跌</option><option>震荡</option>
            </select>
          </div>
          <div style={{ marginBottom: 14 }}>
            <label style={{ fontSize: 11, color: 'var(--muted)', display: 'block', marginBottom: 4 }}>时间窗口</label>
            <select className="form-input" value={horizon} onChange={e => setHorizon(e.target.value)}>
              <option>1周</option><option>2周</option><option>1个月</option><option>3个月</option>
            </select>
          </div>
        </div>
        <div style={{ marginBottom: 14 }}>
          <label style={{ fontSize: 11, color: 'var(--muted)', display: 'block', marginBottom: 4 }}>
            置信度: <span style={{ color: 'var(--primary)', fontFamily: 'var(--font-mono)', fontWeight: 700 }}>{confidence}%</span>
          </label>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <span style={{ fontSize: 11, color: 'var(--muted)', fontFamily: 'var(--font-mono)' }}>0</span>
            <input type="range" min="0" max="100" value={confidence}
              onChange={e => setConfidence(e.target.value)}
              style={{ flex: 1, accentColor: 'var(--primary)' }} />
            <span style={{ fontSize: 11, color: 'var(--muted)', fontFamily: 'var(--font-mono)' }}>100</span>
          </div>
        </div>
        <div style={{ marginBottom: 14 }}>
          <label style={{ fontSize: 11, color: 'var(--muted)', display: 'block', marginBottom: 4 }}>判断依据</label>
          <textarea className="form-input" placeholder="描述你做出此判断的逻辑和依据..." rows="3"
            value={basis} onChange={e => setBasis(e.target.value)}
            style={{ resize: 'vertical' }} />
        </div>
        <div style={{ marginBottom: 14 }}>
          <label style={{ fontSize: 11, color: 'var(--muted)', display: 'block', marginBottom: 4 }}>证伪条件</label>
          <textarea className="form-input" placeholder="什么情况下你会认为判断错误？" rows="2"
            value={falsify} onChange={e => setFalsify(e.target.value)}
            style={{ resize: 'vertical' }} />
        </div>
        {msg && (
          <div style={{ padding: '8px 12px', borderRadius: 4, marginBottom: 12, fontSize: 12,
            background: msg.includes('成功') ? 'var(--up-dim)' : 'var(--down-dim)',
            color: msg.includes('成功') ? 'var(--up)' : 'var(--down)' }}>{msg}</div>
        )}
        <div style={{ marginTop: 22, display: 'flex', gap: 10 }}>
          <button className="btn" onClick={handleSubmit} disabled={submitting}
            style={{ background: 'var(--primary)', color: '#fff', border: 'none', padding: '8px 20px', borderRadius: 4, fontSize: 12, cursor: 'pointer' }}>
            {submitting ? '提交中...' : '提交判断'}
          </button>
          <button className="btn" onClick={handleClear}>清空</button>
        </div>
      </div>
    </div>
  );
}
