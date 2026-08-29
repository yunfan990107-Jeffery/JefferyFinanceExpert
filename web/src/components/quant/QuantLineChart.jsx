import React, { useMemo } from 'react';

const WIDTH = 900;
const HEIGHT = 260;
const PAD = 28;

function normalizePoints(values, min, max) {
  if (!values.length) return '';
  const span = max - min || 1;
  const width = WIDTH - PAD * 2;
  const height = HEIGHT - PAD * 2;
  return values.map((value, index) => {
    const x = PAD + (values.length === 1 ? 0 : index / (values.length - 1)) * width;
    const y = PAD + (1 - (value - min) / span) * height;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(' ');
}

export default function QuantLineChart({ series, emptyText = '等待回测结果' }) {
  const prepared = useMemo(() => {
    const valid = series.filter(item => item.values?.length);
    const values = valid.flatMap(item => item.values).filter(Number.isFinite);
    if (!values.length) return [];
    const min = Math.min(...values);
    const max = Math.max(...values);
    return valid.map(item => ({ ...item, points: normalizePoints(item.values, min, max) }));
  }, [series]);

  if (!prepared.length) return <div className="quant-chart-empty">{emptyText}</div>;

  return (
    <div className="quant-line-chart">
      <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} role="img" aria-label="策略表现曲线">
        {[0, 1, 2, 3, 4].map(index => {
          const y = PAD + index * ((HEIGHT - PAD * 2) / 4);
          return <line key={index} x1={PAD} x2={WIDTH - PAD} y1={y} y2={y} className="quant-chart-grid" />;
        })}
        {prepared.map(item => (
          <polyline key={item.name} points={item.points} fill="none" stroke={item.color} strokeWidth="3" strokeLinejoin="round" strokeLinecap="round" />
        ))}
      </svg>
      <div className="quant-chart-legend">
        {prepared.map(item => <span key={item.name}><i style={{ background: item.color }} />{item.name}</span>)}
      </div>
    </div>
  );
}
