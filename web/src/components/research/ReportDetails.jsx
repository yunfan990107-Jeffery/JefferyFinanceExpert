import React, { useState } from 'react';

const DETAIL_SECTIONS = [
  ['technical', '技术面'],
  ['fundamental', '基本面'],
  ['industry_macro', '行业与宏观'],
  ['news_events', '新闻与事件'],
  ['devil_advocate', '反方观点'],
  ['risk_review', '风险审查'],
];

export default function ReportDetails({ details = {} }) {
  const [open, setOpen] = useState(false);
  return (
    <section className="report-details">
      <button
        type="button"
        className="report-details__toggle"
        aria-expanded={open}
        onClick={() => setOpen(value => !value)}
      >
        {open ? '收起详细研报' : '查看详细研报'}
      </button>
      {open && (
        <div className="report-details__grid">
          {DETAIL_SECTIONS.map(([key, label]) => (
            <article key={key}>
              <h4>{label}</h4>
              <p>{details[key] || '暂无内容'}</p>
            </article>
          ))}
        </div>
      )}
    </section>
  );
}
