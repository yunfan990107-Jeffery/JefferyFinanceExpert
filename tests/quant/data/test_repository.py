from __future__ import annotations

from datetime import date

import duckdb
import pandas as pd
import pytest

from core.quant.contracts import STANDARD_BAR_COLUMNS
from core.quant.data.repository import QuantRepository
from core.quant.errors import QuantError


@pytest.fixture()
def repo(tmp_path) -> QuantRepository:
    repository = QuantRepository(tmp_path / "quant.duckdb")
    repository.initialize()
    return repository


def _raw_daily_frame(
    ts_code: str = "600000.SH",
    trade_date: date = date(2026, 1, 6),
    close: float = 10.0,
    vol: float = 1000.0,
    amount: float = 20000.0,
) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ts_code": ts_code,
                "trade_date": trade_date,
                "open": close - 0.1,
                "high": close + 0.2,
                "low": close - 0.3,
                "close": close,
                "pre_close": close - 0.05,
                "change": 0.05,
                "pct_chg": 0.5,
                "vol": vol,
                "amount": amount,
            }
        ]
    )


def _adj_frame(
    ts_code: str = "600000.SH",
    trade_date: date = date(2026, 1, 6),
    adj_factor: float = 1.0,
) -> pd.DataFrame:
    return pd.DataFrame(
        [{"ts_code": ts_code, "trade_date": trade_date, "adj_factor": adj_factor}]
    )


def _daily_basic_frame(
    ts_code: str = "600000.SH",
    trade_date: date = date(2026, 1, 6),
    limit_status: int = 0,
) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ts_code": ts_code,
                "trade_date": trade_date,
                "close": 10.0,
                "turnover_rate": 1.0,
                "turnover_rate_f": 1.0,
                "volume_ratio": 1.0,
                "total_share": 1e6,
                "float_share": 1e6,
                "free_share": 1e6,
                "total_mv": 1e7,
                "circ_mv": 1e7,
                "limit_status": limit_status,
            }
        ]
    )


def _limit_frame(
    ts_code: str = "600000.SH",
    trade_date: date = date(2026, 1, 6),
    close: float = 10.0,
) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ts_code": ts_code,
                "trade_date": trade_date,
                "pre_close": close,
                "up_limit": round(close * 1.1, 2),
                "down_limit": round(close * 0.9, 2),
            }
        ]
    )


def _security_master_frame() -> pd.DataFrame:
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
                "is_current_st": False,
                "updated_at": date(2026, 1, 5),
            }
        ]
    )


def _table_count(repo: QuantRepository, table: str) -> int:
    row = repo._connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()
    return int(row[0])


def test_initialize_is_idempotent(tmp_path) -> None:
    db_path = tmp_path / "quant.duckdb"
    first = QuantRepository(db_path)
    first.initialize()
    first.initialize()

    second = QuantRepository(db_path)
    second.initialize()


def test_upsert_frame_rejects_unknown_table(repo: QuantRepository) -> None:
    with pytest.raises(QuantError, match="unknown table"):
        repo.upsert_frame("dropped_table", pd.DataFrame({"a": [1]}))

    with pytest.raises(QuantError, match="unknown table"):
        repo.upsert_frame("raw_daily; DROP TABLE raw_daily", pd.DataFrame())


def test_upsert_frame_replaces_duplicate_primary_keys(repo: QuantRepository) -> None:
    first = _raw_daily_frame()
    assert repo.upsert_frame("raw_daily", first) == 1
    assert repo.upsert_frame("raw_adj_factor", _adj_frame()) == 1
    assert _table_count(repo, "raw_daily") == 1

    updated = _raw_daily_frame(close=11.0)
    assert repo.upsert_frame("raw_daily", updated) == 1
    assert _table_count(repo, "raw_daily") == 1

    bars = repo.load_standard_bars(date(2026, 1, 1), date(2026, 1, 31))
    assert len(bars) == 1
    assert bars["close"].iloc[0] == 11.0


def test_standard_units_and_continuous_prices(repo: QuantRepository) -> None:
    repo.upsert_frame("raw_daily", _raw_daily_frame(vol=1000.0, amount=20000.0, close=10.0))
    repo.upsert_frame("raw_adj_factor", _adj_frame(adj_factor=1.5))
    repo.upsert_frame("raw_daily_basic", _daily_basic_frame())
    repo.upsert_frame("raw_stk_limit", _limit_frame())
    repo.upsert_frame("security_master", _security_master_frame())

    bars = repo.load_standard_bars(date(2026, 1, 1), date(2026, 1, 31))

    assert tuple(bars.columns) == STANDARD_BAR_COLUMNS
    row = bars.iloc[0]
    assert row["volume_shares"] == 100_000.0
    assert row["amount_yuan"] == 20_000_000.0
    assert row["close"] == 10.0
    assert row["continuous_close"] == pytest.approx(15.0)
    assert row["continuous_open"] == pytest.approx((10.0 - 0.1) * 1.5)
    assert row["up_limit"] == pytest.approx(11.0)
    assert row["down_limit"] == pytest.approx(9.0)
    assert row["is_suspended"] is False or row["is_suspended"] == False  # noqa: E712
    assert row["is_tradable"] is True or row["is_tradable"] == True  # noqa: E712
    assert row["is_entry_eligible"] is True or row["is_entry_eligible"] == True  # noqa: E712


def test_standard_bars_sorted_by_date_then_code(repo: QuantRepository) -> None:
    codes = ["000001.SZ", "600000.SH", "600519.SH"]
    for day in (date(2026, 1, 6), date(2026, 1, 5)):
        for code in codes:
            repo.upsert_frame("raw_daily", _raw_daily_frame(code, day))
            repo.upsert_frame("raw_adj_factor", _adj_frame(code, day))
            repo.upsert_frame("raw_daily_basic", _daily_basic_frame(code, day))
            repo.upsert_frame("raw_stk_limit", _limit_frame(code, day))

    bars = repo.load_standard_bars(date(2026, 1, 1), date(2026, 1, 31))

    assert len(bars) == 6
    expected_order = [
        (date(2026, 1, 5), "000001.SZ"),
        (date(2026, 1, 5), "600000.SH"),
        (date(2026, 1, 5), "600519.SH"),
        (date(2026, 1, 6), "000001.SZ"),
        (date(2026, 1, 6), "600000.SH"),
        (date(2026, 1, 6), "600519.SH"),
    ]
    actual_order = list(zip(bars["trade_date"], bars["ts_code"]))
    assert actual_order == expected_order


def test_standard_bars_filters_codes_and_dates(repo: QuantRepository) -> None:
    for day in (date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7)):
        repo.upsert_frame("raw_daily", _raw_daily_frame("600000.SH", day))
        repo.upsert_frame("raw_adj_factor", _adj_frame("600000.SH", day))
        repo.upsert_frame("raw_daily_basic", _daily_basic_frame("600000.SH", day))
        repo.upsert_frame("raw_stk_limit", _limit_frame("600000.SH", day))
        repo.upsert_frame("raw_daily", _raw_daily_frame("000001.SZ", day))
        repo.upsert_frame("raw_adj_factor", _adj_frame("000001.SZ", day))
        repo.upsert_frame("raw_daily_basic", _daily_basic_frame("000001.SZ", day))
        repo.upsert_frame("raw_stk_limit", _limit_frame("000001.SZ", day))

    bars = repo.load_standard_bars(
        date(2026, 1, 6), date(2026, 1, 7), ts_codes=["600000.SH"]
    )

    assert set(bars["ts_code"]) == {"600000.SH"}
    assert set(bars["trade_date"]) == {date(2026, 1, 6), date(2026, 1, 7)}


def test_delisted_stock_is_eligible_before_its_delist_date(
    repo: QuantRepository,
) -> None:
    day = date(2019, 12, 31)
    repo.upsert_frame("raw_daily", _raw_daily_frame("600001.SH", day))
    repo.upsert_frame("raw_adj_factor", _adj_frame("600001.SH", day))
    repo.upsert_frame("raw_daily_basic", _daily_basic_frame("600001.SH", day))
    repo.upsert_frame("raw_stk_limit", _limit_frame("600001.SH", day))
    master = _security_master_frame().assign(
        ts_code="600001.SH",
        symbol="600001",
        list_status="D",
        delist_date=date(2020, 6, 30),
    )
    repo.upsert_frame("security_master", master)

    bars = repo.load_standard_bars(date(2019, 1, 1), date(2019, 12, 31))

    assert bool(bars.iloc[0]["is_entry_eligible"])


def test_suspension_marks_not_tradable_but_keeps_row(repo: QuantRepository) -> None:
    repo.upsert_frame("raw_daily", _raw_daily_frame())
    repo.upsert_frame("raw_adj_factor", _adj_frame())
    repo.upsert_frame("raw_daily_basic", _daily_basic_frame())
    repo.upsert_frame("raw_stk_limit", _limit_frame())
    repo.upsert_frame("security_master", _security_master_frame())
    repo.upsert_frame(
        "raw_suspend",
        pd.DataFrame(
            [
                {
                    "ts_code": "600000.SH",
                    "trade_date": date(2026, 1, 6),
                    "suspend_timing": "全天",
                    "suspend_type": "停牌",
                }
            ]
        ),
    )

    bars = repo.load_standard_bars(date(2026, 1, 1), date(2026, 1, 31))
    row = bars.iloc[0]

    assert bool(row["is_suspended"]) is True
    assert bool(row["is_tradable"]) is False
    assert bool(row["is_entry_eligible"]) is False


def test_sync_run_lifecycle_and_data_version(repo: QuantRepository) -> None:
    run_id = repo.begin_sync_run("daily", {"trade_date": "20260106"})
    assert isinstance(run_id, str) and run_id

    assert repo.data_version() == "empty"

    repo.finish_sync_run(run_id, "done", row_count=1)
    repo.upsert_frame("raw_daily", _raw_daily_frame())

    assert repo.data_version() == "20260106"

    row = repo._connection.execute(
        "SELECT endpoint, status, row_count, error FROM sync_run WHERE run_id = ?",
        [run_id],
    ).fetchone()
    assert row == ("daily", "done", 1, None)


def test_corporate_actions_roundtrip_filters_requested_window(
    repo: QuantRepository,
) -> None:
    actions = pd.DataFrame(
        [
            {
                "ts_code": "600000.SH",
                "end_date": date(2023, 12, 31),
                "ann_date": date(2024, 3, 1),
                "div_proc": "实施",
                "stk_div": 0.0,
                "stk_bo_rate": 0.0,
                "stk_co_rate": 0.0,
                "cash_div": 0.2,
                "cash_div_tax": 0.18,
                "record_date": date(2024, 6, 7),
                "ex_date": date(2024, 6, 10),
                "pay_date": date(2024, 6, 12),
                "div_listdate": None,
                "imp_ann_date": date(2024, 6, 5),
                "base_date": date(2023, 12, 31),
                "base_share": 1_000_000.0,
            }
        ]
    )
    assert repo.upsert_frame("raw_dividend", actions) == 1

    loaded = repo.load_corporate_actions(
        date(2024, 6, 1), date(2024, 6, 30)
    )
    outside = repo.load_corporate_actions(
        date(2025, 1, 1), date(2025, 1, 31)
    )

    assert len(loaded) == 1
    assert loaded.iloc[0]["cash_div"] == pytest.approx(0.2)
    assert outside.empty


def test_failed_sync_run_records_error(repo: QuantRepository) -> None:
    run_id = repo.begin_sync_run("adj_factor", {"trade_date": "20260106"})
    repo.finish_sync_run(run_id, "failed", row_count=0, error="timeout")

    row = repo._connection.execute(
        "SELECT status, error FROM sync_run WHERE run_id = ?", [run_id]
    ).fetchone()
    assert row == ("failed", "timeout")


def test_load_trade_dates_respects_calendar(repo: QuantRepository) -> None:
    repo.upsert_frame(
        "trade_calendar",
        pd.DataFrame(
            [
                {
                    "exchange": "SSE",
                    "cal_date": date(2026, 1, 5),
                    "is_open": 1,
                    "pretrade_date": date(2025, 12, 31),
                },
                {
                    "exchange": "SSE",
                    "cal_date": date(2026, 1, 6),
                    "is_open": 0,
                    "pretrade_date": date(2026, 1, 5),
                },
                {
                    "exchange": "SSE",
                    "cal_date": date(2026, 1, 7),
                    "is_open": 1,
                    "pretrade_date": date(2026, 1, 5),
                },
                {
                    "exchange": "SZSE",
                    "cal_date": date(2026, 1, 8),
                    "is_open": 1,
                    "pretrade_date": date(2026, 1, 7),
                },
            ]
        ),
    )

    dates = repo.load_trade_dates(date(2026, 1, 1), date(2026, 1, 31))

    assert dates == [date(2026, 1, 5), date(2026, 1, 7)]


def test_save_quality_issues(repo: QuantRepository) -> None:
    repo.save_quality_issues(
        [
            {
                "severity": "blocker",
                "rule_name": "duplicate_primary_key",
                "table_name": "raw_daily",
                "ts_code": "600000.SH",
                "trade_date": date(2026, 1, 6),
                "detail": "duplicate row",
                "run_id": "run-1",
            }
        ]
    )

    row = repo._connection.execute(
        "SELECT severity, rule_name, table_name FROM data_quality_issue"
    ).fetchone()
    assert row == ("blocker", "duplicate_primary_key", "raw_daily")


def test_experiment_store_roundtrip(repo: QuantRepository) -> None:
    run_id = repo.begin_run({"strategy": "zg_combo_v1", "data_version": "20260106"})

    repo.save_trades(
        run_id,
        [
            {
                "trade_id": "t1",
                "ts_code": "600000.SH",
                "side": "buy",
                "trade_date": date(2026, 1, 6),
                "quantity": 100,
                "price": 10.0,
            }
        ],
    )
    repo.save_equity(
        run_id,
        [
            {
                "trade_date": date(2026, 1, 6),
                "cash": 1000.0,
                "holdings_value": 1000.0,
                "nav": 2000.0,
            }
        ],
    )
    repo.save_metrics(run_id, {"total_return": 0.12, "max_drawdown": -0.05})
    repo.finish_run(run_id, "done")

    con = repo._connection
    assert con.execute(
        "SELECT status FROM backtest_run WHERE run_id = ?", [run_id]
    ).fetchone() == ("done",)
    assert con.execute(
        "SELECT COUNT(*) FROM trade_ledger WHERE run_id = ?", [run_id]
    ).fetchone() == (1,)
    assert con.execute(
        "SELECT COUNT(*) FROM equity_curve WHERE run_id = ?", [run_id]
    ).fetchone() == (1,)
    metrics = con.execute(
        "SELECT metric_name, value FROM backtest_metric WHERE run_id = ?"
        " ORDER BY metric_name",
        [run_id],
    ).fetchall()
    assert metrics == [("max_drawdown", -0.05), ("total_return", 0.12)]


def test_repository_closes_cleanly(repo: QuantRepository) -> None:
    repo.close()
    with pytest.raises(duckdb.Error):
        repo._connection.execute("SELECT 1")
