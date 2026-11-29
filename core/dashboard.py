"""Read-only dashboard cache access. No collection, models, or external writes."""
from contextlib import closing
from datetime import datetime
import json
from math import isfinite
from pathlib import Path
import sqlite3

DB = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"
INDEX_NAMES = {
    "000001": "上证指数", "399001": "深证成指", "399006": "创业板指",
    "000688": "科创50", "000300": "沪深300", "000016": "上证50",
}


def _read(database, source, load):
    result = {"items": [], "status": "unavailable", "source": source,
              "checked_at": datetime.now().astimezone().isoformat()}
    database = Path(database)
    if not database.is_file():
        return result
    try:
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only=ON")
            if not connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (source,)
            ).fetchone():
                return result
            result["items"] = load(connection)
            result["status"] = "cached" if result["items"] else "empty"
    except sqlite3.Error:
        result["status"] = "error"
    return result


def read_cached_news(database=DB, limit=10):
    def load(connection):
        rows = connection.execute(
            "SELECT fingerprint,title,summary,source,published_at,url,payload,fetched_at "
            "FROM intelligence_news_items ORDER BY published_at DESC,fetched_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            try:
                payload = json.loads(item.pop("payload"))
            except (TypeError, ValueError):
                payload = {}
            if isinstance(payload, dict) and payload.get("grade"):
                item["grade"] = payload["grade"]
            items.append(item)
        return items

    return _read(database, "intelligence_news_items", load)


def read_indices(database=DB):
    def load(connection):
        items = []
        for code, name in INDEX_NAMES.items():
            rows = connection.execute(
                "SELECT close,date FROM daily_k WHERE code=? ORDER BY date DESC LIMIT 2", (code,)
            ).fetchall()
            if not rows or rows[0]["close"] is None:
                continue
            close = rows[0]["close"]
            if not isinstance(close, (int, float)) or not isfinite(close) or close <= 0:
                continue
            previous = rows[1]["close"] if len(rows) > 1 else None
            change = round((close / previous - 1) * 100, 2) if (
                isinstance(previous, (int, float)) and isfinite(previous) and previous > 0
            ) else None
            items.append({"code": code, "name": name, "market": "A股", "close": round(close, 2),
                          "change_pct": change, "quote_date": rows[0]["date"] or None})
        return items

    return _read(database, "daily_k", load)


def read_kline(database, code, limit=250):
    def load(connection):
        rows = connection.execute(
            "SELECT date,open,high,low,close,volume FROM daily_k "
            "WHERE code=? ORDER BY date DESC LIMIT ?", (code, limit),
        ).fetchall()
        return [dict(row) for row in reversed(rows)]

    return _read(database, "daily_k", load)
