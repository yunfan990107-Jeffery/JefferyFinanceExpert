import pandas as pd
import pytest

from core.quant.context.active_float import active_free_float_mv_proxy
from core.quant.errors import QuantError


def _row(
    ts_code: str,
    trade_date: str,
    turnover_rate_f: float,
    *,
    free_share: float = 100.0,
    close: float = 2.0,
    continuous_close: float | None = None,
) -> dict:
    row = {
        "ts_code": ts_code,
        "trade_date": pd.Timestamp(trade_date),
        "turnover_rate_f": turnover_rate_f,
        "free_share": free_share,
        "close": close,
    }
    if continuous_close is not None:
        row["continuous_close"] = continuous_close
    return row


def test_active_free_float_mv_proxy_matches_hand_calculated_window_2():
    panel = pd.DataFrame(
        [
            _row("A", "2024-01-01", 10.0),
            _row("A", "2024-01-02", 20.0),
        ]
    )

    result = active_free_float_mv_proxy(panel, window=2)

    second_day = result[result["trade_date"] == pd.Timestamp("2024-01-02")].iloc[0]
    assert second_day["active_ratio_2d"] == pytest.approx(1 - 0.9 * 0.8)
    assert second_day["active_free_float_mv_proxy_2d"] == pytest.approx(56.0)


def test_active_free_float_mv_proxy_uses_close_not_continuous_close():
    panel = pd.DataFrame(
        [
            _row("A", "2024-01-01", 10.0, close=2.0, continuous_close=200.0),
            _row("A", "2024-01-02", 20.0, close=2.0, continuous_close=200.0),
        ]
    )

    result = active_free_float_mv_proxy(panel, window=2)

    second_day = result[result["trade_date"] == pd.Timestamp("2024-01-02")].iloc[0]
    assert second_day["active_free_float_mv_proxy_2d"] == pytest.approx(56.0)


def test_active_free_float_mv_proxy_does_not_roll_across_symbols_and_keeps_daily_rows():
    panel = pd.DataFrame(
        [
            _row("A", "2024-01-01", 50.0),
            _row("A", "2024-01-02", 50.0),
            _row("B", "2024-01-02", 10.0),
            _row("B", "2024-01-03", 20.0),
        ]
    )

    result = active_free_float_mv_proxy(panel, window=2)

    by_key = result.set_index(["ts_code", "trade_date"])
    assert by_key.loc[("A", pd.Timestamp("2024-01-02")), "active_ratio_2d"] == pytest.approx(0.75)
    assert pd.isna(by_key.loc[("B", pd.Timestamp("2024-01-02")), "active_ratio_2d"])
    assert by_key.loc[("B", pd.Timestamp("2024-01-03")), "active_free_float_mv_proxy_2d"] == pytest.approx(56.0)
    assert result["trade_date"].tolist() == sorted(result["trade_date"].tolist())


def test_active_free_float_mv_proxy_does_not_mutate_input_and_validates_contract():
    panel = pd.DataFrame([_row("A", "2024-01-01", 10.0)])
    original = panel.copy(deep=True)

    with pytest.raises(QuantError, match="window"):
        active_free_float_mv_proxy(panel, window=0)
    with pytest.raises(QuantError, match="free_share"):
        active_free_float_mv_proxy(panel.drop(columns=["free_share"]), window=10)

    pd.testing.assert_frame_equal(panel, original)
