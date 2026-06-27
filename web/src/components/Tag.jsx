const TAG_MAP = {
  '权益': 'tag-equity', '固收': 'tag-fixed',
  '商品': 'tag-commodity', '现金': 'tag-cash'
};

export default function Tag({ category }) {
  const cls = TAG_MAP[category] || 'tag-default';
  return (
    <span className={`tag ${cls}`}
      style={{ display: 'inline-block', padding: '1px 6px', borderRadius: 3, fontSize: 9 }}>
      {category}
    </span>
  );
}
