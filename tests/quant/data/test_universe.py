from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from core.quant.data.universe import (
    build_static_pool,
    entry_eligibility,
    historical_eligible,
    is_mainboard,
    pool_codes,
    st_intervals,
)


_EXCHANGE_BY_SUFFIX = {"SH": "SSE", "SZ": "SZSE", "BJ": "BSE"}


def _master_row(
    ts_code: str,
    market: str = "主板",
    list_status: str = "L",
    name: str = "正常股票",
) -> dict:
    suffix = ts_code.split(".")[1]
    return {
        "ts_code": ts_code,
        "symbol": ts_code.split(".")[0],
        "name": name,
        "market": market,
        "exchange": _EXCHANGE_BY_SUFFIX[suffix],
        "list_status": list_status,
        "list_date": date(2000, 1, 1),
        "delist_date": None,
        "is_current_st": "ST" in name.upper(),
    }


def _master_frame(*rows: dict) -> pd.DataFrame:
    return pd.DataFrame([row if row else _master_row(row) for row in rows])


def test_mainboard_check_requires_market_exchange_and_prefix() -> None:
    assert is_mainboard("600000.SH", "主板", "SSE")
    assert is_mainboard("000001.SZ", "主板", "SZSE")
    assert is_mainboard("002415.SZ", "主板", "SZSE")
    assert is_mainboard("605358.SH", "主板", "SSE")

    assert not is_mainboard("600000.SH", "创业板", "SSE")
    assert not is_mainboard("300750.SZ", "主板", "SZSE")  # prefix defense
    assert not is_mainboard("600000.SH", "主板", "SZSE")  # exchange mismatch
    assert not is_mainboard("688981.SH", "科创板", "SSE")
    assert not is_mainboard("830799.BJ", "主板", "BSE")
    assert not is_mainboard("870357.BJ", "北交所", "BSE")


def test_pool_keeps_mainboard_listed_non_st_only() -> None:
    master = pd.DataFrame(
        [
            _master_row("600000.SH"),
            _master_row("000001.SZ"),
            _master_row("002415.SZ"),
            _master_row("300750.SZ", market="创业板"),
            _master_row("688981.SH", market="科创板"),
            _master_row("830799.BJ", market="北交所"),
            _master_row("600001.SH", list_status="D"),
            _master_row("600002.SH", name="*ST示例"),
            _master_row("600003.SH", name="SST退潮"),
        ]
    )

    pool = build_static_pool(master)

    assert set(pool["ts_code"]) == {"600000.SH", "000001.SZ", "002415.SZ"}
    assert pool_codes(master) == {"600000.SH", "000001.SZ", "002415.SZ"}


def test_pool_does_not_filter_by_market_cap() -> None:
    master = pd.DataFrame(
        [
            _master_row("600000.SH") | {"circ_mv": 1e6},
            _master_row("600519.SH") | {"circ_mv": 2e12},
        ]
    )

    pool = build_static_pool(master)

    assert set(pool["ts_code"]) == {"600000.SH", "600519.SH"}


def test_historical_eligibility_uses_listing_window_not_current_status() -> None:
    delisted = _master_row("600001.SH", list_status="D") | {
        "list_date": date(2001, 1, 1),
        "delist_date": date(2020, 6, 30),
    }

    assert historical_eligible(delisted, date(2019, 12, 31))
    assert not historical_eligible(delisted, date(2000, 12, 31))
    assert not historical_eligible(delisted, date(2020, 6, 30))


def test_st_intervals_mark_approximate_history() -> None:
    namechange = pd.DataFrame(
        [
            {
                "ts_code": "600000.SH",
                "name": "ST浦发",
                "start_date": date(2026, 1, 6),
                "end_date": date(2026, 1, 10),
                "ann_date": date(2026, 1, 5),
                "change_reason": "退市风险警示",
            },
            {
                "ts_code": "600000.SH",
                "name": "浦发银行",
                "start_date": date(2026, 1, 11),
                "end_date": None,
                "ann_date": date(2026, 1, 10),
                "change_reason": "摘帽",
            },
        ]
    )

    intervals = st_intervals(namechange)

    assert set(intervals) == {"600000.SH"}
    starts_ends = intervals["600000.SH"]
    assert (date(2026, 1, 6), date(2026, 1, 10)) in starts_ends


def test_entry_eligibility_blocks_st_interval_but_keeps_tradable() -> None:
    bars = pd.DataFrame(
        {
            "ts_code": ["600000.SH"] * 3,
            "trade_date": [
                date(2026, 1, 5),
                date(2026, 1, 6),
                date(2026, 1, 12),
            ],
            "is_tradable": [True, True, True],
        }
    )
    intervals = {"600000.SH": [(date(2026, 1, 6), date(2026, 1, 10))]}
    master = {"600000.SH": _master_row("600000.SH")}

    eligible = entry_eligibility(
        bars["ts_code"], bars["trade_date"], bars["is_tradable"], master, intervals
    )

    assert list(eligible) == [True, False, True]


def test_entry_eligibility_requires_pool_membership_and_tradability() -> None:
    bars = pd.DataFrame(
        {
            "ts_code": ["600000.SH", "300750.SZ", "600000.SH"],
            "trade_date": [date(2026, 1, 5)] * 3,
            "is_tradable": [True, True, False],
        }
    )

    eligible = entry_eligibility(
        bars["ts_code"],
        bars["trade_date"],
        bars["is_tradable"],
        security_master={"600000.SH": _master_row("600000.SH")},
        intervals={},
    )

    assert list(eligible) == [True, False, False]


@pytest.fixture()
def repo(tmp_path):
    from core.quant.data.repository import QuantRepository

    repository = QuantRepository(tmp_path / "quant.duckdb")
    repository.initialize()
    return repository


def test_repository_integration_st_interval_and_pool(repo) -> None:
    days = [date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 12)]
    for day in days:
        repo.upsert_frame(
            "raw_daily",
            pd.DataFrame(
                [
                    {
                        "ts_code": "600000.SH",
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
                ]
            ),
        )
        repo.upsert_frame(
            "raw_adj_factor",
            pd.DataFrame(
                [{"ts_code": "600000.SH", "trade_date": day, "adj_factor": 1.0}]
            ),
        )
        repo.upsert_frame(
            "raw_daily_basic",
            pd.DataFrame(
                [
                    {
                        "ts_code": "600000.SH",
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
                ]
            ),
        )
        repo.upsert_frame(
            "raw_stk_limit",
            pd.DataFrame(
                [
                    {
                        "ts_code": "600000.SH",
                        "trade_date": day,
                        "pre_close": 10.0,
                        "up_limit": 11.0,
                        "down_limit": 9.0,
                    }
                ]
            ),
        )

    repo.upsert_frame(
        "security_master",
        pd.DataFrame([_master_row("600000.SH")]),
    )
    repo.upsert_frame(
        "raw_namechange",
        pd.DataFrame(
            [
                {
                    "ts_code": "600000.SH",
                    "name": "ST浦发",
                    "start_date": date(2026, 1, 6),
                    "end_date": date(2026, 1, 10),
                    "ann_date": date(2026, 1, 5),
                    "change_reason": "退市风险警示",
                }
            ]
        ),
    )

    bars = repo.load_standard_bars(date(2026, 1, 1), date(2026, 1, 31))

    assert len(bars) == 3
    assert list(bars["is_tradable"]) == [True, True, True]
    assert list(bars["is_entry_eligible"]) == [True, False, True]
    assert list(bars["is_st_approx"]) == [False, True, False]
