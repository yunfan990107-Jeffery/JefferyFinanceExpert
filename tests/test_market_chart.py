from contextlib import closing
from datetime import date, datetime, timedelta
import sqlite3

import pytest

from core import data_fetcher
from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository


def exchange_time(day, hour=16):
    return datetime.fromisoformat(f"{day}T{hour:02}:00:00+08:00")


@pytest.fixture
def market_paths(tmp_path, monkeypatch):
    quant = tmp_path / "quant.duckdb"
    cache = tmp_path / "market.sqlite"
    monkeypatch.setenv("QUANT_DB_PATH", str(quant))
    monkeypatch.setattr(data_fetcher, "CACHE_DB", cache)
    monkeypatch.setattr(data_fetcher, "_get_ak", lambda: pytest.fail("chart requested upstream"))
    return QuantSettings.from_env().db_path, cache


def seed_market(path, *, until=date(2026, 11, 27), calendar_through=date(2026, 12, 4),
                holidays=(), sync_status="done", has_primary=True):
    with closing(QuantRepository(path)) as repository:
        repository.initialize()
        db = repository.connection
        start = date(2026, 10, 19)
        days = [start + timedelta(days=offset) for offset in range((calendar_through - start).days + 1)]
        db.executemany("INSERT INTO trade_calendar VALUES ('SSE', ?, ?, NULL)", [
            (day, int(day.weekday() < 5 and day not in holidays)) for day in days
        ])
        if has_primary:
            db.executemany(
                "INSERT INTO raw_daily (ts_code, trade_date, open, high, low, close, vol, amount) "
                "VALUES (?, ?, 10, 12, 8, 11, 100, 1000)",
                [(code, day) for code in ("600900.SH", "600519.SH") for day in days
                 if day <= until and day.weekday() < 5 and day not in holidays],
            )
        db.execute(
            "INSERT INTO sync_run VALUES ('S1', 'daily_partition', ?, ?, ?, 'done', 2, NULL)",
            ['{"trade_date":"20261120"}', datetime(2026, 11, 20, 20), datetime(2026, 11, 20, 20, 1)],
        )
        db.execute(
            "INSERT INTO sync_run VALUES ('S2', 'daily_partition', ?, ?, ?, ?, 0, ?)",
            ['{"trade_date":"20261127"}', datetime(2026, 11, 27, 20), datetime(2026, 11, 27, 20, 1),
             sync_status, "daily data not published yet" if sync_status == "skipped" else "upstream request error"],
        )


def seed_cache(path, source="daily_k", day="2026-08-27"):
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"CREATE TABLE {source} (code, date, open, high, low, close, volume)")
        db.execute(f"INSERT INTO {source} VALUES ('600900', ?, 9, 11, 8, 10, 50)", (day,))
        db.commit()


def test_all_periods_prefer_the_same_current_exchange_history(market_paths):
    from core import market_chart

    quant, cache = market_paths
    seed_market(quant)
    seed_cache(cache)
    now = exchange_time("2026-11-29")
    for code in ("600900", "600519"):
        day, week, month = (market_chart.stock_chart(code, period, 2, now=now)
                            for period in ("day", "week", "month"))
        for response in (day, week, month):
            assert response["as_of"] == response["data"][-1]["date"] == "2026-11-27"
            assert response["source"] == "quant.duckdb/raw_daily"
            assert response["adjustment"] == "unadjusted"
            assert response["status"] == "available"
            assert response["fallback_reason"] is None
        assert day["last_bar_closed"] is True
        assert week["last_bar_closed"] is True
        assert month["last_bar_closed"] is False
        assert week["data"][-1]["volume"] == 500
        assert month["data"][-1]["volume"] == 2000
        assert market_chart.stock_chart(code, "month", 2, now=exchange_time("2026-11-30"))["last_bar_closed"] is False


def test_period_closes_using_holiday_calendar_and_exchange_clock(market_paths):
    from core import market_chart

    quant, _ = market_paths
    seed_market(quant, holidays={date(2026, 11, 27)})
    before, after = (exchange_time("2026-11-26", hour) for hour in (14, 16))
    assert market_chart.stock_chart("600900", "day", 1, now=before)["last_bar_closed"] is False
    assert market_chart.stock_chart("600900", "week", 1, now=before)["last_bar_closed"] is False
    holiday_week = market_chart.stock_chart("600900", "week", 1, now=after)
    assert holiday_week["as_of"] == "2026-11-26"
    assert holiday_week["last_bar_closed"] is True


def test_month_end_requires_calendar_coverage_and_close(market_paths):
    from core import market_chart

    quant, _ = market_paths
    seed_market(quant, until=date(2026, 11, 30), calendar_through=date(2026, 11, 30))
    for hour, closed in [(14, False), (16, True)]:
        quote = market_chart.stock_chart("600900", "month", 1, now=exchange_time("2026-11-30", hour))
        assert quote["as_of"] == "2026-11-30"
        assert quote["last_bar_closed"] is closed


def test_missing_calendar_day_does_not_assert_holiday_close(market_paths):
    from core import market_chart

    quant, _ = market_paths
    seed_market(quant, until=date(2026, 11, 26))
    with closing(QuantRepository(quant)) as repository:
        repository.connection.execute("DELETE FROM trade_calendar WHERE cal_date = DATE '2026-11-27'")
    quote = market_chart.stock_chart("600900", "week", 1, now=exchange_time("2026-11-27"))
    assert quote["as_of"] == "2026-11-26"
    assert quote["last_bar_closed"] is None
    assert market_chart.market_health(now=exchange_time("2026-11-27"))["source"]["status"] == "calendar_unverified"


def test_unreadable_primary_falls_back_without_creating_or_rewriting_sources(market_paths):
    from core import market_chart

    quant, cache = market_paths
    quant.write_text("corrupt db", encoding="utf-8")
    seed_cache(cache)
    before = cache.read_bytes()
    quote = market_chart.stock_chart("600900", "day", 1, now=exchange_time("2026-11-30"))
    assert quote["fallback_reason"] == "primary_unavailable"
    assert quote["source"] == "market_data.sqlite/daily_k"
    assert quote["as_of"] == "2026-08-27"
    assert quote["freshness"] is None
    assert cache.read_bytes() == before
    assert quant.read_text(encoding="utf-8") == "corrupt db"


@pytest.mark.parametrize("table,adjustment", [("daily_k", "unadjusted"), ("kline_cache", "qfq")])
def test_empty_primary_uses_one_local_series_and_keeps_short_history(table, adjustment, market_paths):
    from core import market_chart

    quant, cache = market_paths
    seed_market(quant, has_primary=False, calendar_through=date(2026, 11, 27))
    seed_cache(cache, table, day="2026-11-27")
    for period, count in [("day", 500), ("week", 104), ("month", 48)]:
        quote = market_chart.stock_chart("600900", period, count, now=exchange_time("2026-11-27"))
        assert quote["status"] == "insufficient"
        assert quote["as_of"] == "2026-11-27"
        assert quote["source"] == f"market_data.sqlite/{table}"
        assert quote["adjustment"] == adjustment
        assert quote["fallback_reason"] == "primary_no_bars"
        assert len(quote["data"]) == 1
    assert quote["last_bar_closed"] is None
    assert market_chart.stock_chart("600519", "day", 26, now=exchange_time("2026-11-27"))["status"] == "unavailable"


@pytest.mark.parametrize("run_status,diagnosis", [("skipped", "upstream_not_published"),
                                                  ("failed", "sync_failed"),
                                                  ("done", "source_behind")])
def test_health_distinguishes_stopped_source_failed_sync_and_legacy_date(run_status, diagnosis, market_paths):
    from core import market_chart

    quant, cache = market_paths
    seed_market(quant, until=date(2026, 11, 26), sync_status=run_status)
    seed_cache(cache)
    now = exchange_time("2026-11-28")
    health = market_chart.market_health(now=now)
    assert health["diagnosis"] == diagnosis
    assert health["source"]["latest_trade_date"] == "2026-11-26"
    assert health["source"]["expected_trade_date"] == "2026-11-27"
    assert health["legacy"]["latest_trade_date"] == "2026-08-27"
    assert health["sync"]["status"] == run_status
    assert health["sync"]["last_success_at"] == ("2026-11-27T20:01:00" if run_status == "done" else "2026-11-20T20:01:00")
    assert bool(health["sync"]["reason"]) is (run_status != "done")
    quote = market_chart.stock_chart("600900", "day", 1, now=now)
    assert quote["as_of"] == "2026-11-26"
    assert quote["freshness"] == "behind_market"
    assert quote["diagnosis"] == diagnosis
