import React from 'react';

export default function QuantPageHeader({ eyebrow, title, description, actions }) {
  return (
    <header className="quant-page-header">
      <div>
        <span className="quant-eyebrow">{eyebrow}</span>
        <h2>{title}</h2>
        <p>{description}</p>
      </div>
      {actions && <div className="quant-page-actions">{actions}</div>}
    </header>
  );
}
