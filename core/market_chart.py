"""Read-only A-share chart data and freshness diagnostics for the website."""

from __future__ import annotations

from calendar import monthrange
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import json
from math import isfinite
import re
import sqlite3

import duckdb

from core import data_fetcher
from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository


PRIMARY_SOURCE = "quant.duckdb/raw_daily"
LEGACY_SOURCE = "market_data.sqlite/daily_k"
CACHED_SOURCE = "market_data.sqlite/kline_cache"
EXCHANGE_TZ = timezone(timedelta(hours=8), "Asia/Shanghai")
SESSION_CLOSE = time(15)
BAR_COLUMNS = "date, open, high, low, close, volume"
OHLCV = ("open", "high", "low", "close", "volume")


@dataclass(frozen=True)
class TradingCalendar:
    dates: frozenset[date] = frozenset()
    open_days: tuple[date, ...] = ()

    def latest_closed(self, now: datetime) -> date | None:
        return next((day for day in reversed(self.open_days) if day <= _close_limit(now)), None)

    def covers(self, start: date, end: date) -> bool:
        return all(start + timedelta(days=offset) in self.dates for offset in range((end - start).days + 1))

    def bar_closed(self, day: date, period: str, now: datetime) -> bool | None:
        if day == now.date() and now.time() < SESSION_CLOSE:
            return False
        if period == "day":
            return True
        if period == "week":
            period_end = day + timedelta(days=(4 - day.weekday()) % 7)
        else:
            period_end = day.replace(day=monthrange(day.year, day.month)[1])
        if any(day < session <= period_end for session in self.open_days):
            return False
        return True if self.covers(day, period_end) else None


def _exchange_now(now: datetime | None) -> datetime:
    return now.astimezone(EXCHANGE_TZ) if now else datetime.now(EXCHANGE_TZ)


def _close_limit(now: datetime) -> date:
    return now.date() - timedelta(days=int(now.time() < SESSION_CLOSE))


def _stock_identity(code: str) -> tuple[str, str | None]:
    match = re.fullmatch(r"(?:(SH|SZ|BJ))?(\d{6})(?:\.(SH|SZ|BJ))?", code.upper())
    if not match:
        return code, None
    prefix, bare_code, suffix = match.groups()
    if prefix and suffix and prefix != suffix:
        return code, None
    inferred_exchange = "SH" if bare_code.startswith("6") else "SZ" if bare_code.startswith(("0", "3")) else "BJ"
    exchange = prefix or suffix or inferred_exchange
    # Bare SQLite stock codes cannot distinguish an explicit index alias.
    fallback_code = bare_code if exchange == inferred_exchange else code
    return fallback_code, f"{bare_code}.{exchange}"


def _snapshot_calendar(repository: QuantRepository) -> TradingCalendar:
    all_days = repository.connection.execute(
        "SELECT cal_date, is_open FROM trade_calendar WHERE exchange = 'SSE' ORDER BY cal_date"
    ).fetchall()
    return TradingCalendar(frozenset(day for day, _ in all_days), tuple(day for day, open_ in all_days if open_ == 1))


def _sync_reason(status: str, error: str | None) -> str | None:
    # Provider exception strings can contain request credentials. Use known reason classes.
    if status == "skipped":
        return "上游尚未发布当日日线" if error == "daily data not published yet" else "日线分区已跳过"
    if status == "failed":
        message = (error or "").lower()
        if any(term in message for term in ("timeout", "timed out", "超时")):
            return "日线分区请求超时"
        if any(term in message for term in ("429", "rate limit", "访问频次")):
            return "日线分区请求触发限流"
        if any(term in message for term in ("401", "403", "token", "权限")):
            return "日线分区请求的凭据或权限需要核对"
        return "日线分区同步失败，请查看量化同步日志"
    return None


def _sync_snapshot(repository: QuantRepository) -> dict:
    db = repository.connection
    attempt = db.execute(
        "SELECT status, request_json, started_at, finished_at, error FROM sync_run "
        "WHERE endpoint = 'daily_partition' ORDER BY started_at DESC, run_id DESC LIMIT 1"
    ).fetchone()
    last_success, = db.execute(
        "SELECT MAX(finished_at) FROM sync_run WHERE endpoint = 'daily_partition' AND status = 'done'"
    ).fetchone()
    status, request, started, ended, error = attempt or ("unknown", None, None, None, None)
    params = json.loads(request) if request else None
    target = params.get("trade_date") if isinstance(params, dict) else None
    return {
        "status": status,
        "target_trade_date": date.fromisoformat(target).isoformat() if isinstance(target, str) else None,
        "last_attempt_at": started.isoformat() if started else None,
        "last_finished_at": ended.isoformat() if ended else None,
        "last_success_at": last_success.isoformat() if last_success else None,
        "reason": _sync_reason(status, error),
    }


def _read_quant(code: str | None, end: date, limit: int) -> tuple[list[dict], date | None, TradingCalendar, dict | None]:
    database = QuantSettings.from_env().db_path
    with closing(QuantRepository(database, read_only=True)) as repository:
        bars = data_fetcher.read_raw_stock_kline(repository, code, end, limit) if code else []
        latest, = repository.connection.execute(
            "SELECT MAX(trade_date) FROM raw_daily WHERE trade_date <= ?", [end]
        ).fetchone()
        # Older local databases can expose raw OHLCV without diagnostic tables.
        try:
            calendar = _snapshot_calendar(repository)
        except duckdb.CatalogException:
            calendar = TradingCalendar()
        try:
            sync = _sync_snapshot(repository)
        except (duckdb.CatalogException, ValueError):
            sync = None
    return bars, latest, calendar, sync


def _read_legacy(code: str, end: date, limit: int) -> tuple[list[dict], str | None]:
    try:
        with closing(sqlite3.connect(data_fetcher.CACHE_DB.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            for table, source in [("daily_k", LEGACY_SOURCE), ("kline_cache", CACHED_SOURCE)]:
                try:
                    rows = db.execute(
                        f"SELECT {BAR_COLUMNS} FROM {table} "
                        "WHERE code = ? AND date <= ? ORDER BY date DESC LIMIT ?",
                        (code, end.isoformat(), limit),
                    ).fetchall()
                except sqlite3.OperationalError:
                    continue
                bars = [dict(row) for row in reversed(rows) if _valid_ohlcv(row)]
                if bars:
                    return bars, source
    except sqlite3.Error:
        pass
    return [], None


def _valid_ohlcv(row: sqlite3.Row) -> bool:
    try:
        date.fromisoformat(row["date"])
        return all(isfinite(row[field]) for field in OHLCV)
    except (TypeError, ValueError):
        return False


def _diagnosis(latest: date | None, expected: date | None, sync: dict | None, source_error: bool) -> str | None:
    if source_error:
        return "primary_unavailable"
    if expected is not None and latest is not None and latest >= expected:
        return None
    if sync and sync["status"] == "failed":
        return "sync_failed"
    if sync and sync["status"] == "skipped" and sync["reason"] == "上游尚未发布当日日线":
        return "upstream_not_published"
    if latest is None:
        return "primary_empty"
    return "source_behind" if expected is not None else None


def _market_snapshot(code: str | None, end: date, limit: int) -> tuple:
    try:
        return (*_read_quant(code, end, limit), False)
    except (duckdb.Error, OSError):
        return [], None, TradingCalendar(), None, True


def stock_chart(code: str, period: str, days: int, *, now: datetime | None = None) -> dict:
    """Return a single source of daily bars, aggregated on exchange-local dates."""
    now = _exchange_now(now)
    fallback_code, ts_code = _stock_identity(code)
    requested = min(days, 500) if period != "day" else days
    # Include a full extra group so the first displayed aggregate isn't truncated.
    limit = max(60, {"day": 1, "week": 5, "month": 23}[period] * (requested + 1))
    bars, latest, calendar, sync, unavailable = _market_snapshot(ts_code, now.date(), limit)
    source, fallback_reason = PRIMARY_SOURCE, None
    if not bars:
        fallback_reason = "primary_unavailable" if unavailable else "primary_no_bars"
        bars, source = _read_legacy(fallback_code, now.date(), limit)
    if period != "day":
        bars = data_fetcher.aggregate_kline(bars, period)
    bars = bars[-requested:]
    last_day = date.fromisoformat(bars[-1]["date"]) if bars else None
    expected = calendar.latest_closed(now)
    comparison_day = max((day for day in (latest, expected) if day is not None), default=None)
    if last_day is None or comparison_day is None:
        freshness = None
    elif last_day < comparison_day:
        freshness = "behind_market"
    elif expected and calendar.covers(expected, _close_limit(now)):
        freshness = "current"
    else:
        freshness = "calendar_unverified"
    return {
        "data": bars,
        "status": "unavailable" if not bars else ("insufficient" if len(bars) < days else "available"),
        "requested_bars": days,
        "period": period,
        "source": source,
        "as_of": last_day.isoformat() if last_day else None,
        "adjustment": None if source is None else ("qfq" if source == CACHED_SOURCE else "unadjusted"),
        "last_bar_closed": calendar.bar_closed(last_day, period, now) if last_day else None,
        "market_as_of": latest.isoformat() if latest else None,
        "expected_trade_date": expected.isoformat() if expected else None,
        "freshness": freshness,
        "fallback_reason": fallback_reason,
        "diagnosis": _diagnosis(latest, expected, sync, unavailable),
        "sync_reason": sync["reason"] if sync else None,
    }


def market_health(*, now: datetime | None = None) -> dict:
    """Report local coverage separately from the latest quant sync attempt."""
    now = _exchange_now(now)
    _, latest, calendar, sync, unavailable = _market_snapshot(None, now.date(), 0)
    expected = calendar.latest_closed(now)
    try:
        with closing(sqlite3.connect(data_fetcher.CACHE_DB.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            legacy, = db.execute("SELECT MAX(date) FROM daily_k WHERE date <= ?", (now.date().isoformat(),)).fetchone()
    except sqlite3.Error:
        legacy = None
    if unavailable:
        source_status = "unavailable"
    elif latest is None:
        source_status = "empty"
    elif expected is not None and latest < expected:
        source_status = "behind"
    elif expected and calendar.covers(expected, _close_limit(now)):
        source_status = "current"
    else:
        source_status = "calendar_unverified"
    return {
        "source": {"id": PRIMARY_SOURCE, "status": source_status, "latest_trade_date": latest.isoformat() if latest else None,
                   "expected_trade_date": expected.isoformat() if expected else None},
        "sync": sync or {"status": "unknown", "last_success_at": None, "reason": None},
        "legacy": {"id": LEGACY_SOURCE, "latest_trade_date": legacy},
        "diagnosis": _diagnosis(latest, expected, sync, unavailable),
    }
