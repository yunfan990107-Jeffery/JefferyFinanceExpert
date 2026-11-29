import React, { useState } from 'react';

const COLORS = ['#0b746a','#2563eb','#bd6c25','#825bb7','#567287'];
const format = (value, options = {}) => Number(value).toLocaleString('zh-CN', options);

export default function InvestmentTrend({ dates, series, unit = 'currency', label = '真实市值与本金曲线' }) {
  const [cursor, setCursor] = useState(null);
  const [hidden, setHidden] = useState([]);
  if (dates.length < 2) return null;

  const enabled = series.filter(item => !hidden.includes(item.label));
  const values = enabled.flatMap(item => item.values);
  const low = Math.min(...values);
  const high = Math.max(...values);
  const padding = (high-low || Math.max(Math.abs(high), 1)) * .12;
  const min = unit==='multiple' && low>=0 ? Math.max(0,low-padding) : low-padding;
  const max = high + padding;
  const timestamps = dates.map(day => Date.parse(day + 'T00:00:00Z'));
  const width = 660;
  const left = 60;
  const right = 646;
  const bottom = 186;
  const x = index => left + (right-left)*(timestamps[index]-timestamps[0])/(timestamps.at(-1)-timestamps[0]);
  const y = value => bottom - (bottom-14)*(value-min)/(max-min);
  const index = Math.min(cursor ?? dates.length-1, dates.length-1);
  const pointer = event => {
    const box = event.currentTarget.getBoundingClientRect();
    const position = width * (event.clientX-box.left)/box.width;
    const nearest = timestamps.reduce((best, _, i) => Math.abs(x(i)-position)<Math.abs(x(best)-position) ? i : best, 0);
    setCursor(nearest);
  };
  const valueText = value => {
    if (unit==='percent') return format(value,{style:'percent',maximumFractionDigits:2});
    const number = format(value,{maximumFractionDigits:2});
    return unit==='currency' ? '¥'+number : number+' 倍';
  };

  return <div className="lt-trend">
    <div className="lt-chart-detail" aria-live="off">
      <strong>{dates[index]}</strong>
      {enabled.map(item => <span key={item.label}>{item.label} <b>{valueText(item.values[index])}</b></span>)}
    </div>
    <svg viewBox={'0 0 '+width+' 215'} aria-label={label}
      role="img" tabIndex={0} onPointerMove={pointer} onPointerLeave={() => setCursor(null)}
      onKeyDown={event => {
        if (!['ArrowLeft','ArrowRight'].includes(event.key)) return;
        event.preventDefault();
        setCursor(Math.max(0,Math.min(dates.length-1,index+(event.key==='ArrowLeft' ? -1 : 1))));
      }}>
      {[0,1,2,3].map(tick => {
        const value = min+(max-min)*tick/3;
        const tickLabel = unit==='percent' ? format(value,{style:'percent',maximumFractionDigits:1}) :
          unit==='currency' && Math.abs(value)>=10000 ? format(value/10000,{maximumFractionDigits:1})+'万' : format(value,{maximumFractionDigits:1});
        return <g key={tick}><line x1={left} x2={right} y1={y(value)} y2={y(value)} stroke="#dbe5ec" strokeDasharray="3 4"/>
          <text x={left-8} y={y(value)+4} textAnchor="end">{tickLabel}</text></g>;
      })}
      {[0, Math.floor((dates.length-1)/2), dates.length-1].filter((n,i,a) => a.indexOf(n)===i).map(i =>
        <text key={i} x={x(i)} y={208} textAnchor={i===0 ? 'start' : i===dates.length-1 ? 'end' : 'middle'}>{dates[i]}</text>)}
      {cursor !== null && <line x1={x(index)} x2={x(index)} y1={14} y2={bottom} stroke="#718399" strokeDasharray="4 4"/>}
      {series.map((item,i) => enabled.includes(item) &&
        <g key={item.label}><polyline points={item.values.map((value,n) => x(n)+','+y(value)).join(' ')}
          stroke={COLORS[i%COLORS.length]} strokeWidth={i===0 ? 3 : 2} fill="none" strokeLinejoin="round" strokeLinecap="round"/>
          <circle cx={x(index)} cy={y(item.values[index])} r={4} fill={COLORS[i%COLORS.length]} stroke="white" strokeWidth={1.5}/></g>)}
    </svg>
    <div className="lt-legend" aria-label="选择显示曲线">
      {series.map((item,i) => <button type="button" key={item.label} aria-pressed={!hidden.includes(item.label)}
        onClick={() => setHidden(hidden.includes(item.label) ? hidden.filter(label => label!==item.label) :
          enabled.length>1 ? [...hidden,item.label] : hidden)}>
        <span style={{background:COLORS[i%COLORS.length]}}/>{item.label}</button>)}
    </div>
  </div>;
}
