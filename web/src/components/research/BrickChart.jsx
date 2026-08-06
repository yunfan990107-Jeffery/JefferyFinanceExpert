import React from 'react';

export default function BrickChart({ data = [], height = 96 }) {
  const points = data.filter(item => Number.isFinite(Number(item.value)));
  if (!points.length) {
    return <div className="brick-empty">暂无砖型图数据</div>;
  }

  const width = Math.max(640, points.length * 7);
  const values = points.map(point => Number(point.value));
  const minimum = Math.min(...values);
  const maximum = Math.max(...values);
  const spread = maximum - minimum || 1;
  const x = index => 4 + index * ((width - 8) / Math.max(1, points.length - 1));
  const y = value => 8 + ((maximum - value) / spread) * (height - 20);
  const path = points.map((point, index) => (
    `${index ? 'L' : 'M'} ${x(index).toFixed(1)} ${y(Number(point.value)).toFixed(1)}`
  )).join(' ');

  return (
    <div className="brick-chart" role="img" aria-label="Z 哥砖型趋势图">
      <svg viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none">
        <path d={path} fill="none" stroke="rgba(124,58,237,.28)" strokeWidth="1.5" />
        {points.map((point, index) => (
          <g key={`${point.time}-${index}`}>
            <rect
              x={x(index) - 2.5}
              y={y(Number(point.value)) - 3}
              width="5"
              height="6"
              rx="1"
              fill={point.is_red ? '#DC2626' : '#059669'}
            />
            {(point.green_to_red || point.red_to_green) && (
              <circle
                cx={x(index)}
                cy="4"
                r="2.4"
                fill={point.green_to_red ? '#DC2626' : '#059669'}
              />
            )}
          </g>
        ))}
      </svg>
      <div className="brick-legend">
        <span><i className="brick-swatch brick-swatch--red" />红砖 · 偏强</span>
        <span><i className="brick-swatch brick-swatch--green" />绿砖 · 偏弱</span>
        <span>顶部标记 · 发生转型</span>
      </div>
    </div>
  );
}
