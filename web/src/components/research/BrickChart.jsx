import React from 'react';

function timeKey(time) {
  if (typeof time === 'string') return time;
  if (typeof time === 'number') return new Date(time * 1000).toISOString().slice(0, 10);
  if (time && typeof time === 'object' && time.year && time.month && time.day) {
    return `${time.year}-${String(time.month).padStart(2, '0')}-${String(time.day).padStart(2, '0')}`;
  }
  return '';
}

function shortDate(time) {
  const key = timeKey(time);
  return key ? key.slice(5).replace('-', '/') : '';
}

function isUpBrick({ startValue, endValue, is_red: isRed }) {
  return endValue > startValue || (endValue === startValue && isRed);
}

export default function BrickChart({ data = [], height = 124, visibleRange = null }) {
  const from = timeKey(visibleRange?.from);
  const to = timeKey(visibleRange?.to);
  const series = data
    .map((item, sourceIndex) => ({
      ...item,
      sourceIndex,
      timeKey: timeKey(item.time),
      value: Number(item.value),
    }))
    .filter(item => item.timeKey && Number.isFinite(item.value))
    .map((item, seriesIndex) => ({ ...item, seriesIndex }));
  const points = series.filter(item => (
    (!from || item.timeKey >= from) && (!to || item.timeKey <= to)
  ));

  if (!points.length) {
    return <div className="brick-empty">暂无砖型图数据</div>;
  }

  const bricks = points.map(point => ({
    ...point,
    startValue: series[point.seriesIndex - 1]?.value ?? point.value,
    endValue: point.value,
  }));
  const width = Math.max(640, bricks.length * 12);
  const chartTop = 12;
  const chartBottom = height - 20;
  const plotHeight = Math.max(1, chartBottom - chartTop);
  const values = bricks.flatMap(point => [point.startValue, point.endValue]);
  const rawMinimum = Math.min(...values);
  const rawMaximum = Math.max(...values);
  const rawSpread = rawMaximum - rawMinimum || 1;
  const minimum = rawMinimum - rawSpread * 0.08;
  const maximum = rawMaximum + rawSpread * 0.08;
  const spread = maximum - minimum;
  const left = 12;
  const right = width - 12;
  const bandWidth = (right - left) / bricks.length;
  const brickWidth = Math.max(3, bandWidth * 0.78);
  const x = index => left + index * bandWidth + (bandWidth - brickWidth) / 2;
  const y = value => chartTop + ((maximum - value) / spread) * plotHeight;
  const latest = bricks[bricks.length - 1];
  const latestIsUp = isUpBrick(latest);

  return (
    <div
      className="brick-chart"
      role="img"
      aria-label={`短期砖型图，最新砖值 ${latest.endValue.toFixed(1)}，${latestIsUp ? '红砖偏强' : '绿砖偏弱'}`}
    >
      <div className="brick-chart__header">
        <span className="brick-chart__title">短期砖型图</span>
        <span className={`brick-chart__latest ${latestIsUp ? 'is-up' : 'is-down'}`}>
          {latestIsUp ? '红砖' : '绿砖'} {latest.endValue.toFixed(1)}
        </span>
      </div>
      <div className="brick-chart__viewport">
        <svg
          viewBox={`0 0 ${width} ${height}`}
          preserveAspectRatio="none"
          style={{ height: `${height}px` }}
          aria-hidden="true"
        >
          {[0.25, 0.5, 0.75].map(ratio => (
            <line
              key={ratio}
              className="brick-chart__grid"
              x1="0"
              x2={width}
              y1={chartTop + plotHeight * ratio}
              y2={chartTop + plotHeight * ratio}
            />
          ))}
          {bricks.map((point, index) => {
            const startY = y(point.startValue);
            const endY = y(point.endValue);
            const direction = isUpBrick(point) ? 'up' : 'down';
            const naturalHeight = Math.abs(endY - startY);
            const bodyHeight = Math.max(2.5, naturalHeight);
            const bodyY = naturalHeight < 2.5
              ? (startY + endY) / 2 - bodyHeight / 2
              : Math.min(startY, endY);

            return (
              <g key={`${point.timeKey}-${point.sourceIndex}`} data-brick-time={point.timeKey}>
                <rect
                  className={`brick-chart__body is-${direction}`}
                  data-brick-body=""
                  data-start-value={point.startValue}
                  data-end-value={point.endValue}
                  data-direction={direction}
                  x={x(index)}
                  y={bodyY}
                  width={brickWidth}
                  height={bodyHeight}
                />
              </g>
            );
          })}
          <text className="brick-chart__axis" x="4" y="11">{rawMaximum.toFixed(1)}</text>
          <text className="brick-chart__axis" x="4" y={chartBottom - 2}>{rawMinimum.toFixed(1)}</text>
          <text className="brick-chart__date" x="12" y={height - 5}>{shortDate(bricks[0].timeKey)}</text>
          <text className="brick-chart__date" x={width - 12} y={height - 5} textAnchor="end">
            {shortDate(latest.timeKey)}
          </text>
        </svg>
      </div>
    </div>
  );
}
