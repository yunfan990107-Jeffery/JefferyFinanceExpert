import React from 'react';

export default function QuantMetric({ label, value, detail, tone = 'neutral' }) {
  return (
    <div className={`quant-metric quant-metric--${tone}`}>
      <span>{label}</span>
      <strong>{value}</strong>
      {detail && <small>{detail}</small>}
    </div>
  );
}
