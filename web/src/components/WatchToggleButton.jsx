import React, { useState } from 'react';
import { apiRequest } from '../api';

export default function WatchToggleButton({ code, name, compact = false }) {
  const [state, setState] = useState('idle');
  const addWatch = async () => {
    if (!code || state === 'loading' || state === 'added') return;
    setState('loading');
    try {
      await apiRequest('/api/intelligence/watchlist', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: String(code).replace(/^(sh|sz|bj)/i, ''), name: name || code }),
      });
      setState('added');
    } catch (_error) {
      setState('error');
    }
  };
  const label = state === 'added' ? '已特别关注' : state === 'loading' ? '添加中…' : state === 'error' ? '重试关注' : compact ? '☆ 关注' : '☆ 加入特别关注';
  return <button type="button" className={compact ? 'watch-toggle watch-toggle--compact' : 'watch-toggle'} onClick={addWatch} disabled={!code || state === 'loading' || state === 'added'}>{label}</button>;
}
