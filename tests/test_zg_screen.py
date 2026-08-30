import numpy as np
import pandas as pd
import pytest

from core.zg_screen import (
    is_main_board_stock,
    is_screening_eligible_stock,
    screen_B1,
    screen_DoubleUpFive,
)
from tests.quant.factors.conftest import random_walk_bars


def make_double_up_five_frame() -> pd.DataFrame:
    size = 70
    close = np.linspace(10.0, 14.0, size)
    close[-6:] = [13.4, 13.2, 13.0, 14.2, 14.4, 14.6]
    volume = np.full(size, 100.0)
    volume[-1] = 200.0
    pct_chg = np.zeros(size)
    pct_chg[-8] = 10.0
    turnover = np.full(size, 3.0)
    turnover[-1] = 8.0
    frame = pd.DataFrame(
        {
            "date": pd.date_range("2026-05-01", periods=size, freq="B"),
            "open": close - 0.1,
            "high": close + 0.2,
            "low": close - 0.2,
            "close": close,
            "volume": volume,
            "pct_chg": pct_chg,
            "turnover": turnover,
        }
    )
    frame.attrs["total_mv"] = 20_000_000_001.0
    return frame


def make_b1_v2_frame() -> pd.DataFrame:
    bars = random_walk_bars(0, 300).iloc[:127].copy().reset_index(drop=True)
    return bars.rename(
        columns={"trade_date": "date", "volume_shares": "volume"}
    )[["date", "open", "high", "low", "close", "volume"]]


def test_b1_uses_v2_strict_entry_conditions() -> None:
    result = screen_B1("600000", make_b1_v2_frame())

    assert result == {"hit": True, "score": 6, "details": "6/6"}


def test_b1_v2_requires_current_volume_to_contract() -> None:
    frame = make_b1_v2_frame()
    frame.loc[126, "volume"] = frame.loc[125, "volume"]

    result = screen_B1("600000", frame)

    assert result["hit"] is False
    assert result["score"] == 5


def test_b1_v2_rejects_s1_in_previous_ten_trading_days() -> None:
    frame = make_b1_v2_frame()
    index = 125
    previous_close = float(frame.loc[index - 1, "close"])
    frame.loc[index, ["open", "high", "low", "close"]] = [
        previous_close,
        previous_close * 1.01,
        previous_close * 0.95,
        previous_close * 0.96,
    ]
    prior_average = float(frame.loc[index - 5 : index - 1, "volume"].mean())
    frame.loc[index, "volume"] = prior_average * 1.6

    result = screen_B1("600000", frame)

    assert result["hit"] is False
    assert result["score"] == 5


@pytest.mark.parametrize(
    ("code", "name", "expected"),
    [
        ("600000", "浦发银行", True),
        ("601398", "工商银行", True),
        ("603288", "海天味业", True),
        ("605499", "东鹏饮料", True),
        ("000001", "平安银行", True),
        ("001979", "招商蛇口", True),
        ("002594", "比亚迪", True),
        ("003816", "中国广核", True),
        ("sh600000", "浦发银行", True),
        ("sz000001", "平安银行", True),
        ("300001", "特锐德", False),
        ("688001", "华兴源创", False),
        ("830001", "北交样本", False),
        ("606001", "非主板前缀", False),
        ("600000", "ST浦发", False),
        ("603001", "*ST奥康", False),
        ("510300", "沪深300ETF", False),
    ],
)
def test_main_board_stock_qualification(code, name, expected):
    assert is_main_board_stock(code, name) is expected


def test_screening_eligibility_requires_market_cap_above_twenty_billion():
    assert is_screening_eligible_stock("600000", "浦发银行", 20_000_000_000.0) is False
    assert is_screening_eligible_stock("600000", "浦发银行", 20_000_000_000.01) is True
    assert is_screening_eligible_stock("300001", "特锐德", 50_000_000_000.0) is False


def test_double_up_five_hits_when_all_hard_conditions_pass_with_limit_up_bonus():
    result = screen_DoubleUpFive("600000", make_double_up_five_frame())

    assert result["hit"] is True
    assert result["score"] == 6
    assert result["details"] == "5/5 · 涨停加分 1/1"


def test_double_up_five_does_not_require_price_above_ma20_or_ma60():
    frame = make_double_up_five_frame()
    high_plateau = frame.index[-25:-6]
    frame.loc[high_plateau, "close"] = 20.0
    frame.loc[high_plateau, "open"] = 19.9
    frame.loc[high_plateau, "high"] = 20.2
    frame.loc[high_plateau, "low"] = 19.8
    frame.loc[frame.index[-1], ["open", "high", "low", "close"]] = [
        15.9,
        16.2,
        15.8,
        16.0,
    ]

    result = screen_DoubleUpFive("600000", frame)

    assert frame["close"].iloc[-1] < frame["close"].rolling(20).mean().iloc[-1]
    assert result["hit"] is True
    assert result["details"] == "5/5 · 涨停加分 1/1"


def test_double_up_five_requires_market_cap_strictly_above_twenty_billion():
    frame = make_double_up_five_frame()
    frame.attrs["total_mv"] = 20_000_000_000.0

    assert screen_DoubleUpFive("600000", frame)["hit"] is False

    frame.attrs["total_mv"] = 20_000_000_000.01
    assert screen_DoubleUpFive("600000", frame)["hit"] is True


def test_double_up_five_only_requires_volume_above_five_day_average():
    frame = make_double_up_five_frame()
    frame.loc[frame.index[-10:-5], "volume"] = 200.0
    frame.loc[frame.index[-5:], "volume"] = [100.0, 100.0, 100.0, 100.0, 150.0]

    result = screen_DoubleUpFive("600000", frame)

    assert frame["volume"].iloc[-1] > frame["volume"].tail(5).mean()
    assert frame["volume"].iloc[-1] < frame["volume"].tail(10).mean()
    assert result["hit"] is True
    assert result["details"] == "5/5 · 涨停加分 1/1"


def test_double_up_five_requires_a_recent_five_day_ma_breakout():
    frame = make_double_up_five_frame()
    frame["close"] = np.linspace(10.0, 14.6, len(frame))
    frame["open"] = frame["close"] - 0.1
    frame["high"] = frame["close"] + 0.2
    frame["low"] = frame["close"] - 0.2

    assert screen_DoubleUpFive("600000", frame)["hit"] is False


def test_double_up_five_treats_a_limit_up_within_ten_days_as_a_bonus():
    frame = make_double_up_five_frame()
    frame.loc[frame.index[-10:], "pct_chg"] = 0.0

    result = screen_DoubleUpFive("600000", frame)

    assert result["hit"] is True
    assert result["score"] == 5
    assert result["details"] == "5/5 · 涨停加分 0/1"


def test_double_up_five_missing_turnover_never_hits():
    frame = make_double_up_five_frame().drop(columns="turnover")

    result = screen_DoubleUpFive("600000", frame)

    assert result["hit"] is False
    assert result["score"] == 0
    assert "数据缺失" in result["details"]


def test_double_up_five_calculates_limit_up_when_pct_change_is_missing():
    frame = make_double_up_five_frame().drop(columns="pct_chg")
    limit_up_index = frame.index[-8]
    previous_close = frame.loc[limit_up_index - 1, "close"]
    frame.loc[limit_up_index, "close"] = previous_close * 1.10
    frame.loc[limit_up_index, "open"] = previous_close
    frame.loc[limit_up_index, "high"] = previous_close * 1.11
    frame.loc[limit_up_index, "low"] = previous_close * 0.99

    assert screen_DoubleUpFive("600000", frame)["hit"] is True


def test_double_up_five_requires_turnover_above_five_percent_and_average():
    frame = make_double_up_five_frame()
    frame.loc[frame.index[-1], "turnover"] = 4.9

    assert screen_DoubleUpFive("600000", frame)["hit"] is False


def test_double_up_five_requires_at_least_sixty_five_rows():
    result = screen_DoubleUpFive("600000", make_double_up_five_frame().tail(64))

    assert result == {"hit": False, "score": 0, "details": "数据不足"}
