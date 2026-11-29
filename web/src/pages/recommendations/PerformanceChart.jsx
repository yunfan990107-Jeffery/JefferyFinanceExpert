import React, { useEffect, useRef } from 'react';
import Chart from 'chart.js/auto';

const stamp = (day, time = '15:00') => Date.parse(`${day}T${time}:00+08:00`);
const dateLabel = value => new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Hong_Kong', month: '2-digit', day: '2-digit',
}).format(new Date(value));

export default function PerformanceChart({ data, showReference = true }) {
  const canvas = useRef(null);
  useEffect(() => {
    if (!canvas.current || !data.curve.length) return undefined;
    const reference = data.curve.map(row => ({ x: stamp(row.day), y: row.reference_return == null ? null : row.reference_return * 100 }));
    const nextOpen = data.curve.map(row => ({ x: stamp(row.day), y: row.next_open_return == null ? null : row.next_open_return * 100 }));
    if (data.next_open.baseline_price != null && data.next_open.baseline_date >= data.curve[0].day && data.next_open.baseline_date <= data.curve.at(-1).day) {
      nextOpen.push({ x: stamp(data.next_open.baseline_date, '09:30'), y: 0 });
      nextOpen.sort((a, b) => a.x - b.x);
    }
    const chart = new Chart(canvas.current, {
      type: 'line',
      data: { datasets: [
        { label: '次日开盘参考价', data: nextOpen, borderColor: '#2563eb', backgroundColor: '#2563eb', borderWidth: 2.5, pointRadius: 2, spanGaps: false },
        ...(showReference ? [{ label: '推荐收盘参考价', data: reference, borderColor: '#64748b', backgroundColor: '#64748b', borderWidth: 1.5, borderDash:[5,3],pointRadius: 1.5, spanGaps: false }] : []),
      ] },
      options: {
        responsive: true, maintainAspectRatio: false, animation: false,
        interaction: { mode: 'nearest', intersect: false },
        scales: {
          x: { type: 'linear', min: stamp(data.curve[0].day, '00:00'), max: stamp(data.curve.at(-1).day, '23:59'),
            ticks: { stepSize: 86400000, maxTicksLimit: 7, callback: dateLabel }, grid: { display: false } },
          y: { ticks: { callback: value => `${value.toFixed(1)}%` }, grid: { color: '#e8edf3' } },
        },
        plugins: {
          legend: { position: 'bottom', labels: { usePointStyle: true, boxWidth: 8, font: { size: 12 } } },
          tooltip: { callbacks: {
            title: items => items.length ? new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Hong_Kong',
              year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).format(items[0].parsed.x) : '',
            label: item => `${item.dataset.label}：${item.parsed.y.toFixed(2)}%`,
          } },
        },
      },
    });
    return () => chart.destroy();
  }, [data,showReference]);
  return <div className="picks-chart"><canvas ref={canvas} role="img" aria-label="推荐后双口径涨跌曲线">
    推荐参考价与次日开盘参考价的累计涨跌幅；详细数值见下方表格。
  </canvas></div>;
}
