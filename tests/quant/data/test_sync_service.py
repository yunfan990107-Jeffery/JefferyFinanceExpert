from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from core.quant.data.repository import QuantRepository
from core.quant.data.sync_service import SyncService
from core.quant.errors import QuantError

DATES = [date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7)]
CODES = ["600000.SH", "000001.SZ"]


def _calendar_frame(days: list[date]) -> pd.DataFrame:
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


def _daily_frame(day: date) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ts_code": code,
                "trade_date": day,
                "open": 10.0,
                "high": 10.5,
                "low": 9.8,
                "close": 10.2,
                "pre_close": 10.0,
                "change": 0.2,
                "pct_chg": 2.0,
                "vol": 1000.0,
                "amount": 10200.0,
            }
            for code in CODES
        ]
    )


def _adj_frame(day: date) -> pd.DataFrame:
    return pd.DataFrame(
        [{"ts_code": code, "trade_date": day, "adj_factor": 1.0} for code in CODES]
    )


def _basic_frame(day: date) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ts_code": code,
                "trade_date": day,
                "close": 10.2,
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
            for code in CODES
        ]
    )


def _limit_frame(day: date) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ts_code": code,
                "trade_date": day,
                "pre_close": 10.0,
                "up_limit": 11.0,
                "down_limit": 9.0,
            }
            for code in CODES
        ]
    )


def _moneyflow_frame(day: date) -> pd.DataFrame:
    rows = []
    for code in CODES:
        row = {"ts_code": code, "trade_date": day}
        for size, value in (("sm", 10.0), ("md", 20.0), ("lg", 30.0), ("elg", 40.0)):
            row[f"buy_{size}_vol"] = value
            row[f"buy_{size}_amount"] = value * 2
            row[f"sell_{size}_vol"] = value / 2
            row[f"sell_{size}_amount"] = value
        row["net_mf_vol"] = 50.0
        row["net_mf_amount"] = 100.0
        rows.append(row)
    return pd.DataFrame(rows)


def _fina_frame(code: str) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ts_code": code,
                "ann_date": date(2026, 4, 30),
                "end_date": date(2026, 3, 31),
                "update_flag": "0",
                "roe_yearly": 12.0,
                "q_roe": 3.0,
                "q_dt_roe": 2.8,
                "grossprofit_margin": 30.0,
                "q_gsprofit_margin": 29.0,
                "debt_to_assets": 45.0,
                "ocf_to_or": 0.2,
                "q_ocf_to_sales": 0.18,
                "q_sales_yoy": 8.0,
                "q_netprofit_yoy": 10.0,
                "dt_netprofit_yoy": 9.0,
            },
            {
                "ts_code": code,
                "ann_date": date(2026, 8, 28),
                "end_date": date(2026, 6, 30),
                "update_flag": "0",
                "roe_yearly": 13.0,
            },
        ]
    )


def _valuation_frame(day: date) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ts_code": code,
                "trade_date": day,
                "pe_ttm": 12.0,
                "pb": 1.5,
                "ps_ttm": 2.0,
                "dv_ttm": 3.0,
            }
            for code in CODES
        ]
    )


def _forecast_frame(code: str) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ts_code": code,
                "ann_date": date(2026, 4, 15),
                "end_date": date(2026, 3, 31),
                "forecast_type": "预增",
                "p_change_min": 30.0,
                "p_change_max": 50.0,
                "net_profit_min": 1000.0,
                "net_profit_max": 1200.0,
                "last_parent_net": 800.0,
                "first_ann_date": date(2026, 4, 15),
            },
            {
                "ts_code": code,
                "ann_date": date(2026, 8, 28),
                "end_date": date(2026, 6, 30),
                "forecast_type": "略增",
                "p_change_min": 5.0,
                "p_change_max": 10.0,
                "net_profit_min": 1000.0,
                "net_profit_max": 1100.0,
                "last_parent_net": 900.0,
                "first_ann_date": date(2026, 8, 28),
            },
        ]
    )


def _stock_basic_frame() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ts_code": "600000.SH",
                "symbol": "600000",
                "name": "浦发银行",
                "market": "主板",
                "exchange": "SSE",
                "list_status": "L",
                "list_date": date(1999, 11, 10),
                "delist_date": None,
            },
            {
                "ts_code": "000001.SZ",
                "symbol": "000001",
                "name": "平安银行",
                "market": "主板",
                "exchange": "SZSE",
                "list_status": "L",
                "list_date": date(1991, 4, 3),
                "delist_date": None,
            },
        ]
    )


class FakeProvider:
    """Records every call and serves synthetic frames for DATES."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.trade_dates: list[date] = list(DATES)
        self.failures: dict[tuple[str, date], Exception] = {}
        self.empty_daily: set[date] = set()

    def _record(self, name: str, *args: object) -> None:
        self.calls.append((name, args))

    def _maybe_fail(self, name: str, day: date) -> None:
        error = self.failures.get((name, day))
        if error is not None:
            raise error

    @property
    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def count(self, name: str, day: date | None = None) -> int:
        return sum(
            1
            for call_name, args in self.calls
            if call_name == name and (day is None or day in args)
        )

    def stock_basic(self) -> pd.DataFrame:
        self._record("stock_basic")
        return _stock_basic_frame()

    def trade_calendar(self, start: date, end: date) -> pd.DataFrame:
        self._record("trade_calendar", start, end)
        days = [day for day in self.trade_dates if start <= day <= end]
        return _calendar_frame(days)

    def name_changes(self) -> pd.DataFrame:
        self._record("name_changes")
        return pd.DataFrame(
            columns=["ts_code", "name", "start_date", "end_date", "ann_date", "change_reason"]
        )

    def dividends(self, ts_code: str) -> pd.DataFrame:
        self._record("dividends", ts_code)
        return pd.DataFrame(
            [
                {
                    "ts_code": ts_code,
                    "end_date": date(2023, 12, 31),
                    "ann_date": date(2024, 3, 1),
                    "div_proc": "实施",
                    "stk_div": 0.0,
                    "stk_bo_rate": 0.0,
                    "stk_co_rate": 0.0,
                    "cash_div": 0.2,
                    "cash_div_tax": 0.18,
                    "record_date": DATES[0],
                    "ex_date": DATES[1],
                    "pay_date": DATES[2],
                    "div_listdate": None,
                    "imp_ann_date": date(2024, 6, 5),
                    "base_date": date(2023, 12, 31),
                    "base_share": 1_000_000.0,
                }
            ]
        )

    def daily(self, trade_date: date) -> pd.DataFrame:
        self._record("daily", trade_date)
        self._maybe_fail("daily", trade_date)
        if trade_date in self.empty_daily:
            return pd.DataFrame()
        return _daily_frame(trade_date)

    def adj_factor(self, trade_date: date) -> pd.DataFrame:
        self._record("adj_factor", trade_date)
        self._maybe_fail("adj_factor", trade_date)
        return _adj_frame(trade_date)

    def daily_basic(self, trade_date: date) -> pd.DataFrame:
        self._record("daily_basic", trade_date)
        self._maybe_fail("daily_basic", trade_date)
        return _basic_frame(trade_date)

    def moneyflow(self, trade_date: date) -> pd.DataFrame:
        self._record("moneyflow", trade_date)
        self._maybe_fail("moneyflow", trade_date)
        return _moneyflow_frame(trade_date)

    def financial_indicators(
        self, ts_code: str, start: date, end: date
    ) -> pd.DataFrame:
        self._record("financial_indicators", ts_code, start, end)
        error = self.failures.get(("financial_indicators", ts_code))
        if error is not None:
            raise error
        return _fina_frame(ts_code)

    def daily_valuation(self, trade_date: date) -> pd.DataFrame:
        self._record("daily_valuation", trade_date)
        self._maybe_fail("daily_valuation", trade_date)
        return _valuation_frame(trade_date)

    def forecasts(self, ts_code: str, start: date, end: date) -> pd.DataFrame:
        self._record("forecasts", ts_code, start, end)
        error = self.failures.get(("forecasts", ts_code))
        if error is not None:
            raise error
        return _forecast_frame(ts_code)

    def stock_limits(self, trade_date: date) -> pd.DataFrame:
        self._record("stock_limits", trade_date)
        self._maybe_fail("stock_limits", trade_date)
        return _limit_frame(trade_date)

    def suspensions(self, trade_date: date) -> pd.DataFrame:
        self._record("suspensions", trade_date)
        self._maybe_fail("suspensions", trade_date)
        return pd.DataFrame(columns=["ts_code", "trade_date", "suspend_timing", "suspend_type"])

    def index_daily(self, ts_code: str, start: date, end: date) -> pd.DataFrame:
        self._record("index_daily", ts_code, start, end)
        return pd.DataFrame(
            columns=[
                "ts_code",
                "trade_date",
                "open",
                "high",
                "low",
                "close",
                "pre_close",
                "change",
                "pct_chg",
                "vol",
                "amount",
            ]
        )

    def industry_classify(self, src: str = "SW2021") -> pd.DataFrame:
        self._record("industry_classify", src)
        return pd.DataFrame(
            [
                {
                    "index_code": "801010.SI",
                    "industry_name": "农林牧渔",
                    "level": "L1",
                    "industry_code": "110000",
                    "parent_code": None,
                    "src": src,
                }
            ]
        )

    def industry_members(
        self, index_code: str, level: str = "L1", is_new: str = "Y"
    ) -> pd.DataFrame:
        self._record("industry_members", index_code, level, is_new)
        return pd.DataFrame(
            [
                {
                    "index_code": index_code,
                    "ts_code": "600000.SH",
                    "in_date": date(2020, 1, 2) if is_new == "Y" else date(2018, 1, 2),
                    "out_date": None if is_new == "Y" else date(2019, 12, 31),
                    "is_new": is_new,
                }
            ]
        )


@pytest.fixture()
def repo(tmp_path) -> QuantRepository:
    repository = QuantRepository(tmp_path / "quant.duckdb")
    repository.initialize()
    return repository


@pytest.fixture()
def provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture()
def service(provider: FakeProvider, repo: QuantRepository) -> SyncService:
    return SyncService(provider=provider, repository=repo)


def _raw_count(repo: QuantRepository, table: str) -> int:
    return int(repo.connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])


def test_sync_industry_metadata_is_audited_and_idempotent(
    service: SyncService,
    provider: FakeProvider,
    repo: QuantRepository,
) -> None:
    service.sync_industry_metadata()
    service.sync_industry_metadata()

    assert provider.count("industry_classify") == 2
    assert provider.count("industry_members") == 4
    assert _raw_count(repo, "raw_industry_classify") == 1
    assert _raw_count(repo, "raw_industry_member") == 2
    member_calls = [args for name, args in provider.calls if name == "industry_members"]
    assert member_calls == [
        ("801010.SI", "L1", "Y"),
        ("801010.SI", "L1", "N"),
        ("801010.SI", "L1", "Y"),
        ("801010.SI", "L1", "N"),
    ]
    endpoints = repo.connection.execute(
        "SELECT endpoint, status FROM sync_run "
        "WHERE endpoint IN ('index_classify', 'index_member_all')"
    ).fetchall()
    assert len(endpoints) == 4
    assert all(status == "done" for _, status in endpoints)


def test_backfill_calls_endpoints_in_fixed_order(service: SyncService, provider: FakeProvider) -> None:
    service.backfill(DATES[0], DATES[-1])

    expected: list[str] = ["stock_basic", "name_changes", "trade_calendar"]
    for _ in DATES:
        expected += ["daily", "adj_factor", "daily_basic", "stock_limits", "suspensions"]
    expected += ["index_daily"]

    assert provider.names == expected
    assert provider.calls[-1][1] == ("000300.SH", DATES[0], DATES[-1])


def test_backfill_second_run_is_idempotent(
    service: SyncService, provider: FakeProvider, repo: QuantRepository
) -> None:
    service.backfill(DATES[0], DATES[-1])
    counts = {table: _raw_count(repo, table) for table in (
        "raw_daily", "raw_adj_factor", "raw_daily_basic", "raw_stk_limit", "security_master"
    )}
    assert counts["raw_daily"] == len(DATES) * len(CODES)

    service.backfill(DATES[0], DATES[-1])

    for day in DATES:
        assert provider.count("daily", day) == 1
    assert _raw_count(repo, "raw_daily") == counts["raw_daily"]
    assert repo.data_version() == DATES[-1].strftime("%Y%m%d")


def test_moneyflow_backfill_is_resumable_and_idempotent(
    service: SyncService, provider: FakeProvider, repo: QuantRepository
) -> None:
    repo.upsert_frame("trade_calendar", _calendar_frame(DATES))
    provider.failures[("moneyflow", DATES[1])] = RuntimeError("temporary failure")

    with pytest.raises(QuantError, match="20260106"):
        service.sync_moneyflow(DATES[0], DATES[-1])
    assert _raw_count(repo, "raw_moneyflow") == len(CODES)

    del provider.failures[("moneyflow", DATES[1])]
    service.sync_moneyflow(DATES[0], DATES[-1])
    service.sync_moneyflow(DATES[0], DATES[-1])

    assert _raw_count(repo, "raw_moneyflow") == len(DATES) * len(CODES)
    assert provider.count("moneyflow", DATES[0]) == 1
    assert provider.count("moneyflow", DATES[1]) == 2
    assert provider.count("moneyflow", DATES[2]) == 1


def test_financial_indicator_sync_is_resumable_point_in_time_and_idempotent(
    service: SyncService, provider: FakeProvider, repo: QuantRepository
) -> None:
    repo.upsert_frame("security_master", service._fetch_stock_basic())
    failed_code = "600000.SH"
    provider.failures[("financial_indicators", failed_code)] = RuntimeError(
        "temporary failure"
    )

    with pytest.raises(QuantError, match=failed_code):
        service.sync_financial_indicators(date(2016, 1, 1), date(2026, 8, 27))
    assert _raw_count(repo, "raw_fina_indicator") == 1

    del provider.failures[("financial_indicators", failed_code)]
    service.sync_financial_indicators(date(2016, 1, 1), date(2026, 8, 27))
    service.sync_financial_indicators(date(2016, 1, 1), date(2026, 8, 27))

    rows = repo.connection.execute(
        "SELECT ts_code, ann_date FROM raw_fina_indicator ORDER BY ts_code"
    ).fetchall()
    assert rows == [("000001.SZ", date(2026, 4, 30)), ("600000.SH", date(2026, 4, 30))]
    fina_calls = [args for name, args in provider.calls if name == "financial_indicators"]
    assert [args[0] for args in fina_calls].count("000001.SZ") == 1
    assert [args[0] for args in fina_calls].count(failed_code) == 2


def test_financial_announcement_sync_uses_report_period_lookback(
    service: SyncService, provider: FakeProvider, repo: QuantRepository
) -> None:
    repo.upsert_frame("security_master", service._fetch_stock_basic())
    start, end = date(2026, 8, 28), date(2026, 9, 28)

    service.sync_financial_announcements(start, end)
    service.sync_financial_announcements(start, end)

    rows = repo.connection.execute(
        "SELECT ts_code, ann_date, end_date FROM raw_fina_indicator "
        "ORDER BY ts_code"
    ).fetchall()
    assert rows == [
        ("000001.SZ", date(2026, 8, 28), date(2026, 6, 30)),
        ("600000.SH", date(2026, 8, 28), date(2026, 6, 30)),
    ]
    calls = [args for name, args in provider.calls if name == "financial_indicators"]
    assert len(calls) == len(CODES)
    assert all(call[1] < start and call[2] == end for call in calls)
    assert repo.completed_endpoint_codes("fina_indicator_announcements", start, end) == set(CODES)


def test_daily_valuation_sync_is_resumable_and_idempotent(
    service: SyncService, provider: FakeProvider, repo: QuantRepository
) -> None:
    repo.upsert_frame("trade_calendar", _calendar_frame(DATES))
    provider.failures[("daily_valuation", DATES[1])] = RuntimeError("temporary")

    with pytest.raises(QuantError, match="20260106"):
        service.sync_daily_valuation(DATES[0], DATES[-1])
    assert _raw_count(repo, "raw_daily_valuation") == len(CODES)

    del provider.failures[("daily_valuation", DATES[1])]
    service.sync_daily_valuation(DATES[0], DATES[-1])
    service.sync_daily_valuation(DATES[0], DATES[-1])

    assert _raw_count(repo, "raw_daily_valuation") == len(DATES) * len(CODES)
    assert provider.count("daily_valuation", DATES[0]) == 1
    assert provider.count("daily_valuation", DATES[1]) == 2
    assert provider.count("daily_valuation", DATES[2]) == 1


def test_forecast_sync_is_resumable_filters_future_and_is_idempotent(
    service: SyncService, provider: FakeProvider, repo: QuantRepository
) -> None:
    repo.upsert_frame("security_master", service._fetch_stock_basic())
    failed_code = "600000.SH"
    provider.failures[("forecasts", failed_code)] = RuntimeError("temporary")

    with pytest.raises(QuantError, match=failed_code):
        service.sync_forecasts(date(2016, 1, 1), date(2026, 8, 27))
    assert _raw_count(repo, "raw_forecast") == 1

    del provider.failures[("forecasts", failed_code)]
    service.sync_forecasts(date(2016, 1, 1), date(2026, 8, 27))
    service.sync_forecasts(date(2016, 1, 1), date(2026, 8, 27))

    assert _raw_count(repo, "raw_forecast") == 2
    assert provider.count("forecasts") == 3


def test_mid_partition_failure_does_not_advance_watermark(
    service: SyncService, provider: FakeProvider, repo: QuantRepository
) -> None:
    provider.failures[("adj_factor", DATES[2])] = RuntimeError("tushare adj_factor failed")

    with pytest.raises(QuantError, match="20260107"):
        service.backfill(DATES[0], DATES[-1])

    assert repo.data_version() == DATES[1].strftime("%Y%m%d")
    assert _raw_count(repo, "raw_daily") == 2 * len(CODES)

    del provider.failures[("adj_factor", DATES[2])]
    service.backfill(DATES[0], DATES[-1])

    assert repo.data_version() == DATES[-1].strftime("%Y%m%d")
    assert provider.count("daily", DATES[0]) == 1
    assert provider.count("daily", DATES[1]) == 1
    assert provider.count("daily", DATES[2]) == 2
    assert _raw_count(repo, "raw_daily") == len(DATES) * len(CODES)


def test_sync_latest_only_fetches_new_days(
    service: SyncService, provider: FakeProvider, repo: QuantRepository
) -> None:
    service.backfill(DATES[0], DATES[-1])

    new_day = date(2026, 1, 8)
    provider.trade_dates.append(new_day)

    service.sync_latest(end=new_day)

    assert repo.data_version() == new_day.strftime("%Y%m%d")
    assert provider.count("daily", new_day) == 1
    for day in DATES:
        assert provider.count("daily", day) == 1
    assert _raw_count(repo, "raw_daily") == (len(DATES) + 1) * len(CODES)


def test_sync_latest_without_data_raises(service: SyncService) -> None:
    with pytest.raises(QuantError, match="backfill"):
        service.sync_latest(end=DATES[-1])


def test_sync_metadata_writes_master_and_calendar(
    service: SyncService, provider: FakeProvider, repo: QuantRepository
) -> None:
    service.sync_metadata(DATES[0], DATES[-1])

    master = repo.connection.execute(
        "SELECT ts_code, is_current_st FROM security_master ORDER BY ts_code"
    ).fetchall()
    assert master == [("000001.SZ", False), ("600000.SH", False)]
    assert _raw_count(repo, "trade_calendar") == len(DATES)
    assert provider.names == ["stock_basic", "name_changes", "trade_calendar"]


def test_sync_metadata_marks_current_st(service: SyncService, repo: QuantRepository) -> None:
    basic = _stock_basic_frame()
    basic.loc[0, "name"] = "*ST浦发"
    provider = FakeProvider()
    provider.stock_basic = lambda: basic  # type: ignore[method-assign]
    service = SyncService(provider=provider, repository=repo)

    service.sync_metadata(DATES[0], DATES[-1])

    row = repo.connection.execute(
        "SELECT is_current_st FROM security_master WHERE ts_code = '600000.SH'"
    ).fetchone()
    assert row == (True,)


def test_sync_corporate_actions_fetches_each_mainboard_security(
    service: SyncService, provider: FakeProvider, repo: QuantRepository
) -> None:
    service.sync_metadata(DATES[0], DATES[-1])

    service.sync_corporate_actions(DATES[0], DATES[-1])

    assert provider.count("dividends") == len(CODES)
    assert _raw_count(repo, "raw_dividend") == len(CODES)

    service.sync_corporate_actions(DATES[0], DATES[-1])
    assert provider.count("dividends") == len(CODES)


def test_backfill_skips_partition_without_daily_data(
    service: SyncService, provider: FakeProvider, repo: QuantRepository
) -> None:
    provider.empty_daily = {DATES[2]}

    service.backfill(DATES[0], DATES[-1])

    assert repo.data_version() == DATES[1].strftime("%Y%m%d")
    row = repo.connection.execute(
        "SELECT status FROM sync_run WHERE endpoint = 'daily_partition' "
        "AND request_json LIKE '%20260107%'"
    ).fetchone()
    assert row == ("skipped",)
    assert _raw_count(repo, "raw_daily") == 2 * len(CODES)

    provider.empty_daily = set()
    service.backfill(DATES[0], DATES[-1])

    assert repo.data_version() == DATES[-1].strftime("%Y%m%d")
    assert _raw_count(repo, "raw_daily") == len(DATES) * len(CODES)
    assert provider.count("daily", DATES[2]) == 2
