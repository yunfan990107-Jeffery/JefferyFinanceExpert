import numpy as np
import pandas as pd
import pytest

from core.zg_screen import (
    is_main_board_stock,
    is_screening_eligible_stock,
    screen_B1,
    screen_DoubleUpFive,
)


def make_price_frame(size: int = 70) -> pd.DataFrame:
    close = np.full(size, 10.0)
    return pd.DataFrame(
        {
            "date": pd.date_range("2026-05-01", periods=size, freq="B"),
            "open": close - 0.05,
            "high": close + 0.10,
            "low": close - 0.10,
            "close": close,
            "volume": np.full(size, 100.0),
        }
    )


def make_double_up_five_v2_frame() -> pd.DataFrame:
    frame = make_price_frame()
    last = frame.index[-1]
    frame.loc[last, ["open", "high", "low", "close", "volume"]] = [
        10.02,
        10.35,
        9.98,
        10.30,
        130.0,
    ]
    return frame


def b1_v3_factor_result(*, entry_hit: bool = True) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "strict_hit_4_of_4": True,
                "small_positive_candle": True,
                "signal_volume_contracted": True,
                "no_s1_previous_10": True,
                "impulse_structure_passed": True,
                "up_down_volume_ratio": 1.8,
                "pullback_structure_passed": True,
                "entry_hit": entry_hit,
                "score_0_100": 86.4,
            }
        ]
    )


def test_b1_screen_uses_structured_v3(monkeypatch) -> None:
    calls = []

    def compute(ref, bars):
        calls.append(ref)
        return b1_v3_factor_result()

    monkeypatch.setattr("core.zg_screen.compute_factor_by_ref", compute)

    result = screen_B1("600000", make_price_frame())

    assert calls == ["zg.b1.v3"]
    assert result["hit"] is True
    assert result["score"] == pytest.approx(86.4)
    assert result["details"] == "结构 6/6"


def test_b1_hit_comes_only_from_factor_entry_hit(monkeypatch) -> None:
    monkeypatch.setattr(
        "core.zg_screen.compute_factor_by_ref",
        lambda ref, bars: b1_v3_factor_result(entry_hit=False),
    )

    result = screen_B1("600000", make_price_frame())

    assert result["hit"] is False
    assert all(result["checks"].values())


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


def test_screening_eligibility_no_longer_uses_market_cap():
    assert is_screening_eligible_stock("600000", "浦发银行", None) is True
    assert is_screening_eligible_stock("600000", "浦发银行", 1.0) is True
    assert is_screening_eligible_stock("300001", "特锐德", 50_000_000_000.0) is False


def test_double_up_five_uses_v2_without_market_cap_or_turnover() -> None:
    frame = make_double_up_five_v2_frame()

    result = screen_DoubleUpFive("600000", frame)

    assert result["hit"] is True
    assert "turnover" not in frame.columns
    assert "total_mv" not in frame.attrs
    assert set(result["checks"]) == {
        "当日真上穿MA5",
        "成交量大于此前5日均量",
        "阳线",
        "收盘突破昨日高点",
        "强势收盘位置",
        "上影线可控",
        "当日涨幅1%~5%",
        "距离MA5不超过3%",
    }


def test_double_up_five_requires_cross_on_signal_day() -> None:
    frame = make_double_up_five_v2_frame()
    following = frame.iloc[-1].copy()
    following["date"] = frame["date"].iloc[-1] + pd.offsets.BDay(1)
    following[["open", "high", "low", "close", "volume"]] = [
        10.25,
        10.45,
        10.20,
        10.40,
        140.0,
    ]
    frame = pd.concat([frame, following.to_frame().T], ignore_index=True)

    assert screen_DoubleUpFive("600000", frame)["hit"] is False


def test_double_up_five_requires_volume_above_prior_five_average() -> None:
    frame = make_double_up_five_v2_frame()
    frame.loc[frame.index[-1], "volume"] = 100.0

    result = screen_DoubleUpFive("600000", frame)

    assert result["hit"] is False
    assert result["checks"]["成交量大于此前5日均量"] is False


def test_double_up_five_returns_continuous_factor_score() -> None:
    result = screen_DoubleUpFive("600000", make_double_up_five_v2_frame())

    assert 0.0 <= result["score"] <= 100.0
    assert result["details"] == "反转质量 8/8"


def test_double_up_five_requires_at_least_sixty_rows() -> None:
    result = screen_DoubleUpFive("600000", make_double_up_five_v2_frame().tail(59))

    assert result == {"hit": False, "score": 0, "details": "数据不足"}
