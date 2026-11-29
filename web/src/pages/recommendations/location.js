import { useEffect, useState } from 'react';

export function readPickLocation() {
  const p = new URLSearchParams(window.location.search);
  return { tab: p.get('picks') === 'history' ? 'history' : 'today', report: p.get('report') || '',
    pick: p.get('pick') || '', view: ['research','performance'].includes(p.get('view')) ? p.get('view') : 'chart',
    q: p.get('q') || '', start: p.get('from') || '', end: p.get('to') || '', asset: p.get('asset') || '',
    status: p.get('decision') || '', offset: Math.max(0,Number(p.get('offset')) || 0) };
}
export function updatePickLocation(patch, replace = false) {
  const url = new URL(window.location.href);
  Object.entries(patch).forEach(([key,value]) => value == null || value === '' || value === 0
    ? url.searchParams.delete(key) : url.searchParams.set(key,String(value)));
  if (url.href === window.location.href) return;
  window.history[replace ? 'replaceState' : 'pushState'](window.history.state,'',url);
  window.dispatchEvent(new PopStateEvent('popstate'));
}
export function usePickLocation() {
  const [location,setLocation] = useState(readPickLocation);
  useEffect(() => {
    const read = () => setLocation(readPickLocation());
    window.addEventListener('popstate',read);
    return () => window.removeEventListener('popstate',read);
  },[]);
  return location;
}
export const pct = value => value == null ? '—' : `${value>0?'+':''}${(value*100).toFixed(2)}%`;
export const dateTime = value => value ? new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Hong_Kong',
  month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(value)) : '尚无记录';
export const tone = value => value>0 ? 'picks-up' : value<0 ? 'picks-down' : '';
