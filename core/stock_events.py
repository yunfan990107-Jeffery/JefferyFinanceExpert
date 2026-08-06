"""Synchronous public-company event facts."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def get_stock_events(code: str) -> list[dict]:
    events: list[dict] = []
    try:
        import akshare as ak

        frame = ak.stock_fhps_em(symbol="分红")
        if frame is not None and not frame.empty and "代码" in frame.columns:
            for _, row in frame[frame["代码"].astype(str) == code].head(10).iterrows():
                events.append(
                    {
                        "type": "分红",
                        "date": str(row.get("除权除息日", ""))[:10],
                        "detail": str(row.get("分红方案", ""))[:300],
                    }
                )
    except Exception:
        logger.exception("Stock event retrieval failed for %s", code)

    seen: set[tuple[str, str, str]] = set()
    result = []
    for event in sorted(events, key=lambda item: item.get("date") or "9999"):
        key = (event["type"], event["date"], event["detail"])
        if key not in seen:
            seen.add(key)
            result.append(event)
    return result[:10]
