from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from core.quant.data.quality import (
    DATA_REVISION_WHITELIST,
    assert_no_blockers,
    blocking_issues,
    check_adjustment_coverage,
    check_daily_basic_coverage,
    check_daily_frame,
    is_whitelisted,
)
from core.quant.errors import DataQualityError


def _daily_frame(**overrides) -> pd.DataFrame:
    row = {
        "ts_code": "600000.SH",
        "trade_date": date(2026, 1, 6),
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
    row.update(overrides)
    return pd.DataFrame([row])


def test_duplicate_primary_key_is_blocker() -> None:
    frame = pd.concat([_daily_frame(), _daily_frame()], ignore_index=True)

    issues = check_daily_frame(frame)

    blockers = blocking_issues(issues)
    assert blockers, "duplicate rows must produce a blocker"
    assert all(issue["rule_name"] == "duplicate_primary_key" for issue in blockers)
    assert all(issue["severity"] == "blocker" for issue in blockers)


def test_invalid_ohlc_is_blocker() -> None:
    low_above = check_daily_frame(_daily_frame(low=10.5))
    high_below = check_daily_frame(_daily_frame(high=9.8))

    assert any(i["rule_name"] == "invalid_ohlc" for i in blocking_issues(low_above))
    assert any(i["rule_name"] == "invalid_ohlc" for i in blocking_issues(high_below))


def test_non_finite_price_is_blocker() -> None:
    issues = check_daily_frame(_daily_frame(close=float("nan")))
    assert any(i["rule_name"] == "non_finite_price" for i in blocking_issues(issues))

    issues = check_daily_frame(_daily_frame(open=float("inf")))
    assert any(i["rule_name"] == "non_finite_price" for i in blocking_issues(issues))


def test_negative_volume_or_amount_is_blocker() -> None:
    issues = check_daily_frame(_daily_frame(vol=-1.0))
    assert any(i["rule_name"] == "negative_volume" for i in blocking_issues(issues))

    issues = check_daily_frame(_daily_frame(amount=-5.0))
    assert any(i["rule_name"] == "negative_amount" for i in blocking_issues(issues))


def test_clean_daily_frame_has_no_blockers() -> None:
    issues = check_daily_frame(_daily_frame())
    assert blocking_issues(issues) == []


def test_missing_adjustment_factor_is_blocker() -> None:
    daily = _daily_frame()
    adj = pd.DataFrame(
        [{"ts_code": "600000.SH", "trade_date": date(2026, 1, 6), "adj_factor": 1.0}]
    )
    assert blocking_issues(check_adjustment_coverage(daily, adj)) == []

    empty_adj = pd.DataFrame(columns=["ts_code", "trade_date", "adj_factor"])
    issues = check_adjustment_coverage(daily, empty_adj)
    blockers = blocking_issues(issues)
    assert any(i["rule_name"] == "missing_adjustment_factor" for i in blockers)
    assert blockers[0]["ts_code"] == "600000.SH"


def test_missing_daily_basic_field_is_warning_only() -> None:
    basic = pd.DataFrame(
        [
            {
                "ts_code": "600000.SH",
                "trade_date": date(2026, 1, 6),
                "turnover_rate": float("nan"),
                "volume_ratio": 1.0,
            }
        ]
    )

    issues = check_daily_basic_coverage(basic)

    assert issues, "missing non-critical field must be reported"
    assert all(issue["severity"] == "warning" for issue in issues)
    assert assert_no_blockers(issues) is None


def test_assert_no_blockers_raises_data_quality_error() -> None:
    issues = check_daily_frame(_daily_frame(vol=-1.0))

    with pytest.raises(DataQualityError) as exc_info:
        assert_no_blockers(issues)

    message = str(exc_info.value)
    assert "negative_volume" in message
    assert "600000.SH" in message
    assert "20260106" in message


def test_whitelist_marks_known_source_errors() -> None:
    assert ("920489.BJ", "2014-06-18", "invalid_ohlc") in DATA_REVISION_WHITELIST
    assert is_whitelisted("920489.BJ", date(2014, 6, 18), "invalid_ohlc")
    assert not is_whitelisted("600000.SH", date(2014, 6, 18), "invalid_ohlc")
    assert not is_whitelisted("920489.BJ", date(2014, 6, 19), "invalid_ohlc")


def test_whitelisted_issues_do_not_block(tmp_path) -> None:
    from core.quant.data.repository import QuantRepository

    repo = QuantRepository(tmp_path / "quant.duckdb")
    repo.initialize()
    # 920489.BJ 的已知源错误（白名单内），日期必须与白名单条目一致。
    repo.upsert_frame(
        "raw_daily",
        _daily_frame(
            ts_code="920489.BJ",
            trade_date=date(2014, 6, 18),
            low=10.88,
            close=10.81,
        ),
    )
    repo.upsert_frame(
        "raw_adj_factor",
        pd.DataFrame(
            [
                {
                    "ts_code": "920489.BJ",
                    "trade_date": date(2014, 6, 18),
                    "adj_factor": 1.0,
                }
            ]
        ),
    )

    bars = repo.load_standard_bars(date(2014, 6, 1), date(2014, 6, 30))
    assert len(bars) == 1


def test_blockers_prevent_standard_bar_loading(tmp_path) -> None:
    from core.quant.data.repository import QuantRepository

    repo = QuantRepository(tmp_path / "quant.duckdb")
    repo.initialize()
    repo.upsert_frame("raw_daily", _daily_frame())
    # no adj_factor rows at all -> blocker

    with pytest.raises(DataQualityError, match="missing_adjustment_factor"):
        repo.load_standard_bars(date(2026, 1, 1), date(2026, 1, 31))
