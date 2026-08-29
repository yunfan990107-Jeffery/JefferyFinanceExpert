from __future__ import annotations

import json
from datetime import date, timedelta

import pandas as pd
import pytest

from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository
from core.quant.data.sync_service import SyncService
from core.quant.service import QuantService

CODES = ("600000.SH", "600001.SH", "600002.SH")

STRATEGY_JSON = {
    "strategy_id": "e2e_simple_v1",
    "version": "1.0.0",
    "universe": "current_mainboard_non_st",
    "factors": [{"name": "price.ma", "version": "1.0.0", "params": {"period": 5}}],
    "entry": {"field": "price.ma.ma", "op": "gt", "value": 0},
    "ranking": {"field": "price.ma.ma", "direction": "desc"},
    "exit_profile": "trend_risk_v1",
    "portfolio": {"max_positions": 2, "target_weight": 0.5},
    "execution": {"signal_at": "close", "fill_at": "next_open"},
}


def _trading_dates(count: int) -> list[date]:
    days: list[date] = []
    current = date(2026, 1, 5)
    while len(days) < count:
        if current.weekday() < 5:
            days.append(current)
        current += timedelta(days=1)
    return days


def _close_for(code_index: int, day_index: int) -> float:
    base = 10.0 + code_index * 5.0
    if code_index == 0:  # 持续上涨
        return base * (1.0 + 0.01 * day_index)
    if code_index == 1:  # 先涨后跌，触发止损
        if day_index < 30:
            return base * (1.0 + 0.01 * day_index)
        return base * (1.0 + 0.01 * 30) * (1.0 - 0.02 * (day_index - 30))
    return base + 0.1 * (day_index % 5)  # 横盘


class FakeProvider:
    def __init__(self, days: list[date]) -> None:
        self._days = days
        self.calls: list[str] = []

    def stock_basic(self) -> pd.DataFrame:
        self.calls.append("stock_basic")
        return pd.DataFrame(
            [
                {
                    "ts_code": code,
                    "symbol": code.split(".")[0],
                    "name": f"测试{index}",
                    "market": "主板",
                    "exchange": "SSE",
                    "list_status": "L",
                    "list_date": date(2000, 1, 1),
                    "delist_date": None,
                }
                for index, code in enumerate(CODES)
            ]
        )

    def trade_calendar(self, start: date, end: date) -> pd.DataFrame:
        self.calls.append("trade_calendar")
        days = [day for day in self._days if start <= day <= end]
        return pd.DataFrame(
            [
                {
                    "exchange": "SSE",
                    "cal_date": day,
                    "is_open": 1,
                    "pretrade_date": days[i - 1] if i else date(2025, 12, 31),
                }
                for i, day in enumerate(days)
            ]
        )

    def name_changes(self) -> pd.DataFrame:
        self.calls.append("name_changes")
        return pd.DataFrame(
            columns=[
                "ts_code",
                "name",
                "start_date",
                "end_date",
                "ann_date",
                "change_reason",
            ]
        )

    def daily(self, trade_date: date) -> pd.DataFrame:
        self.calls.append("daily")
        day_index = self._days.index(trade_date)
        return pd.DataFrame(
            [
                {
                    "ts_code": code,
                    "trade_date": trade_date,
                    "open": close * 0.99,
                    "high": close * 1.02,
                    "low": close * 0.98,
                    "close": close,
                    "pre_close": _close_for(code_index, max(day_index - 1, 0)),
                    "change": 0.0,
                    "pct_chg": 1.0,
                    "vol": 1000.0 + code_index * 100.0,
                    "amount": 20000.0,
                }
                for code_index, (code, close) in enumerate(
                    (code, _close_for(code_index, day_index))
                    for code_index, code in enumerate(CODES)
                )
            ]
        )

    def adj_factor(self, trade_date: date) -> pd.DataFrame:
        self.calls.append("adj_factor")
        return pd.DataFrame(
            [
                {"ts_code": code, "trade_date": trade_date, "adj_factor": 1.0}
                for code in CODES
            ]
        )

    def daily_basic(self, trade_date: date) -> pd.DataFrame:
        self.calls.append("daily_basic")
        return pd.DataFrame(
            [
                {
                    "ts_code": code,
                    "trade_date": trade_date,
                    "close": _close_for(code_index, self._days.index(trade_date)),
                    "turnover_rate": 1.0,
                    "turnover_rate_f": 1.0,
                    "volume_ratio": 1.0,
                    "total_share": 1e6,
                    "float_share": 1e6,
                    "free_share": 1e6,
                    "total_mv": 1e7,
                    "circ_mv": 1e7,
                    "limit_status": 0,
                }
                for code_index, code in enumerate(CODES)
            ]
        )

    def stock_limits(self, trade_date: date) -> pd.DataFrame:
        self.calls.append("stock_limits")
        return pd.DataFrame(
            [
                {
                    "ts_code": code,
                    "trade_date": trade_date,
                    "pre_close": close,
                    "up_limit": round(close * 1.1, 2),
                    "down_limit": round(close * 0.9, 2),
                }
                for code_index, (code, close) in enumerate(
                    (code, _close_for(code_index, self._days.index(trade_date)))
                    for code_index, code in enumerate(CODES)
                )
            ]
        )

    def suspensions(self, trade_date: date) -> pd.DataFrame:
        self.calls.append("suspensions")
        return pd.DataFrame(
            columns=["ts_code", "trade_date", "suspend_timing", "suspend_type"]
        )

    def index_daily(self, ts_code: str, start: date, end: date) -> pd.DataFrame:
        self.calls.append("index_daily")
        return pd.DataFrame(
            [
                {
                    "ts_code": ts_code,
                    "trade_date": day,
                    "open": 4000.0,
                    "high": 4100.0,
                    "low": 3900.0,
                    "close": 4000.0 + i,
                    "pre_close": 4000.0,
                    "change": 1.0,
                    "pct_chg": 0.02,
                    "vol": 1e6,
                    "amount": 1e9,
                }
                for i, day in enumerate(self._days)
                if start <= day <= end
            ]
        )


@pytest.fixture()
def days() -> list[date]:
    return _trading_dates(60)


@pytest.fixture()
def setup(tmp_path, days: list[date]):
    repository = QuantRepository(tmp_path / "quant.duckdb")
    repository.initialize()
    provider = FakeProvider(days)
    SyncService(provider=provider, repository=repository).backfill(
        days[0], days[-1]
    )
    settings = QuantSettings(
        db_path=tmp_path / "quant.duckdb",
        runs_path=tmp_path / "runs",
        tushare_token=None,
    )
    strategy_path = tmp_path / "strategy.json"
    strategy_path.write_text(
        json.dumps(STRATEGY_JSON, ensure_ascii=False), encoding="utf-8"
    )
    service = QuantService(settings=settings, repository=repository)
    return service, strategy_path, days


def test_end_to_end_backtest_roundtrip(setup) -> None:
    service, strategy_path, days = setup

    run_id = service.submit_backtest(strategy_path, days[0], days[-1])
    service.execute_backtest(run_id, strategy_path, days[0], days[-1])

    status = service.run_status(run_id)
    assert status["status"] == "done", status

    report = service.run_report(run_id)
    assert report["run_id"] == run_id
    assert report["metrics"]["trade_count"] >= 1
    assert report["trades"], "expected at least one fill"
    assert all(trade["reason"] for trade in report["trades"])
    assert len(report["equity_curve"]) == 61
    limitations = [item["id"] for item in report["limitations"]]
    assert "historical_universe" in limitations
    assert "historical_st_approx" in limitations
    assert "daily_bar_fill_model" in limitations
    assert "cost_parameters" in limitations


def test_end_to_end_rerun_is_reproducible(setup) -> None:
    service, strategy_path, days = setup

    first = service.submit_backtest(strategy_path, days[0], days[-1])
    service.execute_backtest(first, strategy_path, days[0], days[-1])
    second = service.submit_backtest(strategy_path, days[0], days[-1])
    service.execute_backtest(second, strategy_path, days[0], days[-1])

    first_report = service.run_report(first)
    second_report = service.run_report(second)

    assert first_report["trades"] == second_report["trades"]
    assert first_report["equity_curve"] == second_report["equity_curve"]
    assert first_report["metrics"] == second_report["metrics"]


def test_end_to_end_persists_store_records(setup) -> None:
    service, strategy_path, days = setup
    run_id = service.submit_backtest(strategy_path, days[0], days[-1])
    service.execute_backtest(run_id, strategy_path, days[0], days[-1])

    repository = service._ensure_repository()
    assert repository.connection.execute(
        "SELECT status FROM backtest_run WHERE run_id = ?", [run_id]
    ).fetchone() == ("done",)
    assert repository.connection.execute(
        "SELECT COUNT(*) FROM trade_ledger WHERE run_id = ?", [run_id]
    ).fetchone() == (len(service.run_report(run_id)["trades"]),)
    assert repository.connection.execute(
        "SELECT COUNT(*) FROM equity_curve WHERE run_id = ?", [run_id]
    ).fetchone() == (61,)


def test_backtest_uses_pre_start_bars_only_as_factor_warmup(setup) -> None:
    service, strategy_path, days = setup
    start, end = days[10], days[20]

    run_id = service.submit_backtest(strategy_path, start, end)
    service.execute_backtest(run_id, strategy_path, start, end)
    report = service.run_report(run_id)

    buys = [trade for trade in report["trades"] if trade["side"] == "buy"]
    assert buys[0]["trade_date"] == days[11].isoformat()
    assert report["equity_curve"][0]["trade_date"] == (
        start - timedelta(days=1)
    ).isoformat()
    assert len(report["equity_curve"]) == 12


def test_data_status_reports_watermark(setup) -> None:
    service, _, days = setup

    status = service.data_status()

    assert status["data_version"] == days[-1].strftime("%Y%m%d")
    assert status["has_token"] is False

    audit = service.audit_data(days[0], days[-1])
    assert audit["bars"] == 180
    assert audit["blockers"] == []
