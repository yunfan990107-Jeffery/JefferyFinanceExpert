"""News normalization, source quality, deduplication, and price reaction facts."""

from __future__ import annotations

from datetime import date
import hashlib
import re


OFFICIAL_MARKERS = (
    "证券交易所", "上交所", "深交所", "北交所", "巨潮", "证监会", "国务院",
    "人民银行", "央行", "统计局", "公司公告", "官方",
)
MAINSTREAM_MARKERS = (
    "财联社", "证券时报", "新华社", "财新", "上海证券报", "中国证券报",
    "第一财经", "路透", "Reuters", "彭博", "Bloomberg", "央视新闻",
)
SOCIAL_MARKERS = ("股吧", "微博", "雪球", "社交", "论坛", "贴吧")


def source_tier(source: str) -> int:
    source = str(source or "")
    if any(marker.lower() in source.lower() for marker in OFFICIAL_MARKERS):
        return 1
    if any(marker.lower() in source.lower() for marker in MAINSTREAM_MARKERS):
        return 2
    if any(marker.lower() in source.lower() for marker in SOCIAL_MARKERS):
        return 4
    return 3


def _canonical_title(title: str) -> str:
    return re.sub(r"[^0-9a-zA-Z\u4e00-\u9fff]+", "", str(title).lower())


def _fingerprint(code: str, title: str) -> str:
    canonical = f"{code}|{_canonical_title(title)}"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def normalize_news_item(raw: dict, *, code: str = "") -> dict | None:
    title = str(raw.get("title") or raw.get("新闻标题") or raw.get("标题") or "").strip()
    if not title:
        return None
    source = str(raw.get("source") or raw.get("文章来源") or raw.get("来源") or "未知来源").strip()
    published_at = str(
        raw.get("time") or raw.get("发布时间") or raw.get("date") or date.today().isoformat()
    ).strip()
    return {
        "fingerprint": _fingerprint(code, title),
        "code": str(code),
        "title": title[:300],
        "summary": str(raw.get("summary") or raw.get("新闻内容") or raw.get("摘要") or "").strip()[:1500],
        "published_at": published_at[:32],
        "url": str(raw.get("url") or raw.get("新闻链接") or "").strip()[:1200],
        "source": source[:120],
        "source_tier": int(raw.get("source_tier") or source_tier(source)),
        "sources": [{"name": source[:120], "tier": int(raw.get("source_tier") or source_tier(source))}],
    }


def merge_news_items(items: list[dict], *, code: str = "") -> list[dict]:
    grouped: dict[str, dict] = {}
    for raw in items:
        item = normalize_news_item(raw, code=code)
        if item is None:
            continue
        key = item["fingerprint"]
        current = grouped.get(key)
        if current is None:
            grouped[key] = item
            continue
        known = {source["name"] for source in current["sources"]}
        for source in item["sources"]:
            if source["name"] not in known:
                current["sources"].append(source)
        if item["source_tier"] < current["source_tier"]:
            current.update(
                source=item["source"],
                source_tier=item["source_tier"],
                url=item["url"] or current["url"],
            )
        if len(item["summary"]) > len(current["summary"]):
            current["summary"] = item["summary"]
    return sorted(
        grouped.values(),
        key=lambda item: (item["source_tier"], item["published_at"], item["title"]),
    )


def evaluate_source_quality(items: list[dict]) -> dict:
    official = {item.get("source", "") for item in items if item.get("source_tier") == 1}
    mainstream = {item.get("source", "") for item in items if item.get("source_tier") == 2}
    social = sum(1 for item in items if item.get("source_tier") == 4)
    direction_allowed = bool(official) or len(mainstream) >= 2
    return {
        "direction_allowed": direction_allowed,
        "official_sources": len(official),
        "mainstream_sources": len(mainstream),
        "social_items": social,
        "reason": "verified" if direction_allowed else "insufficient_verified_sources",
    }


def calculate_market_reaction(prices: list[dict], event_date: date) -> dict:
    rows = sorted(
        (
            row for row in prices
            if row.get("date") and row.get("close") is not None
        ),
        key=lambda row: row["date"],
    )
    base_index = next(
        (index for index, row in enumerate(rows) if str(row["date"])[:10] >= event_date.isoformat()),
        None,
    )
    if base_index is None:
        return {"return_1d": None, "return_3d": None, "return_5d": None, "volume_ratio_1d": None}
    base = float(rows[base_index]["close"])

    def horizon_return(sessions: int):
        target = base_index + sessions
        if target >= len(rows) or not base:
            return None
        return round((float(rows[target]["close"]) / base - 1) * 100, 2)

    volume_ratio = None
    if base_index + 1 < len(rows):
        base_volume = float(rows[base_index].get("volume") or 0)
        next_volume = float(rows[base_index + 1].get("volume") or 0)
        if base_volume > 0:
            volume_ratio = round(next_volume / base_volume, 2)
    return {
        "return_1d": horizon_return(1),
        "return_3d": horizon_return(3),
        "return_5d": horizon_return(5),
        "volume_ratio_1d": volume_ratio,
    }
