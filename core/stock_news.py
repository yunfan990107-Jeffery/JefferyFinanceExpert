"""Synchronous stock-news fact retrieval; sentiment belongs to analyzers."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def search_news(code: str, name: str = "", limit: int = 20) -> list[dict]:
    queries = [code] + ([name] if name else [])
    items = []
    seen = set()
    for query in queries:
        try:
            import akshare as ak

            frame = ak.stock_news_em(stock=query)
            if frame is None or frame.empty:
                continue
            for _, row in frame.head(limit).iterrows():
                title = str(row.get("新闻标题", row.get("标题", ""))).strip()
                if not title:
                    continue
                url = str(row.get("新闻链接", ""))[:1000]
                key = (title, url)
                if key in seen:
                    continue
                seen.add(key)
                items.append({
                    "title": title[:200],
                    "summary": str(row.get("新闻内容", row.get("摘要", "")))[:500],
                    "time": str(row.get("发布时间", ""))[:19],
                    "source": str(row.get("文章来源", ""))[:100],
                    "url": url,
                })
        except Exception:
            logger.exception("Stock news retrieval failed for %s", code)
    return sorted(items, key=lambda item: item.get("time") or "", reverse=True)[:limit]
