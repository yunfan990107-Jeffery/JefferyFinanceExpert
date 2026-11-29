"""D24 量价与动量衰竭退出的指标和状态机测试。"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from core.quant.strategy.staged_exhaustion_exit import (
    ExitVariant,
    StagedExhaustionExitRules,
    confirmed_macd_top_divergence,
    prepare_staged_exit_frame,
)
from core.quant.engine.portfolio import Position
from core.quant.strategy.zg_exit import ExitAction


def _bars(
    closes: list[float],
    *,
    highs: list[float] | None = None,
    lows: list[float] | None = None,
    opens: list[float] | None = None,
    volumes: list[float] | None = None,
) -> pd.DataFrame:
    count = len(closes)
    start = date(2025, 1, 1)
    return pd.DataFrame(
        {
            "ts_code": ["600000.SH"] * count,
            "trade_date": [start + timedelta(days=index) for index in range(count)],
            "continuous_open": opens or closes,
            "continuous_high": highs or [value + 0.2 for value in closes],
            "continuous_low": lows or [value - 0.2 for value in closes],
            "continuous_close": closes,
            "volume_shares": volumes or [100.0] * count,
        }
    )


def test_macd_divergence_is_emitted_only_after_two_right_bars() -> None:
    high = pd.Series([1.0, 2.0, 3.0, 2.0, 1.0, 2.0, 3.0, 4.0, 3.0, 2.0])
    dif = pd.Series([0.1, 0.5, 1.0, 0.6, 0.2, 0.3, 0.6, 0.8, 0.4, 0.1])

    signal = confirmed_macd_top_divergence(high, dif, radius=2, max_gap=20)

    assert not signal.iloc[7]
    assert not signal.iloc[8]
    assert signal.iloc[9]
    assert int(signal.sum()) == 1


def test_appending_future_rows_does_not_change_historical_divergence() -> None:
    high = pd.Series([1.0, 2.0, 3.0, 2.0, 1.0, 2.0, 3.0, 4.0, 3.0, 2.0])
    dif = pd.Series([0.1, 0.5, 1.0, 0.6, 0.2, 0.3, 0.6, 0.8, 0.4, 0.1])

    short = confirmed_macd_top_divergence(high.iloc[:-1], dif.iloc[:-1])
    full = confirmed_macd_top_divergence(high, dif)

    pd.testing.assert_series_equal(
        short.reset_index(drop=True),
        full.iloc[:-1].reset_index(drop=True),
    )


def test_equal_high_inside_pivot_window_is_not_a_unique_swing_high() -> None:
    high = pd.Series([1.0, 2.0, 3.0, 3.0, 1.0, 2.0, 3.0, 4.0, 3.0, 2.0])
    dif = pd.Series([0.1, 0.5, 1.0, 0.9, 0.2, 0.3, 0.6, 0.8, 0.4, 0.1])

    signal = confirmed_macd_top_divergence(high, dif)

    assert not signal.any()


def test_prepare_frame_computes_macd_with_sixty_day_warmup() -> None:
    bars = _bars([10.0 + index * 0.1 for index in range(70)])

    frame = prepare_staged_exit_frame(bars)

    assert frame.loc[:58, "__dif"].isna().all()
    assert pd.notna(frame.loc[59, "__dif"])
    assert pd.notna(frame.loc[59, "__dea"])
    assert pd.notna(frame.loc[59, "__macd_hist"])
    assert frame.loc[4, "__ma5"] == 10.2


def test_volume_price_exhaustion_requires_new_high_volume_and_weak_close() -> None:
    closes = [10.0] * 20 + [10.1, 10.2]
    highs = [10.5] * 20 + [10.4, 11.0]
    lows = [9.5] * 20 + [9.8, 9.8]
    opens = [10.0] * 20 + [10.0, 10.5]
    volumes = [100.0] * 21 + [150.0]

    frame = prepare_staged_exit_frame(
        _bars(closes, highs=highs, lows=lows, opens=opens, volumes=volumes)
    )

    assert frame.iloc[-1].__prior_high20 == 10.5
    assert frame.iloc[-1].__prior_volume5 == 100.0
    assert frame.iloc[-1].__volume_price_exhaustion


def test_strong_high_volume_close_is_not_exhaustion() -> None:
    closes = [10.0] * 20 + [10.1, 10.9]
    highs = [10.5] * 20 + [10.4, 11.0]
    lows = [9.5] * 20 + [9.8, 9.8]
    opens = [10.0] * 20 + [10.0, 10.2]
    volumes = [100.0] * 21 + [200.0]

    frame = prepare_staged_exit_frame(
        _bars(closes, highs=highs, lows=lows, opens=opens, volumes=volumes)
    )

    assert not frame.iloc[-1].__volume_price_exhaustion


def test_zero_range_bar_is_not_volume_price_exhaustion() -> None:
    closes = [10.0] * 21 + [10.5]
    highs = [10.0] * 21 + [10.5]
    lows = [10.0] * 21 + [10.5]
    volumes = [100.0] * 21 + [200.0]

    frame = prepare_staged_exit_frame(
        _bars(closes, highs=highs, lows=lows, opens=closes, volumes=volumes)
    )

    assert not frame.iloc[-1].__volume_price_exhaustion


def _exit_frame(
    *,
    macd_signal: bool = True,
    volume_signal: bool = False,
) -> pd.DataFrame:
    dates = [
        date(2025, 1, 2),
        date(2025, 1, 3),
        date(2025, 1, 6),
        date(2025, 1, 7),
        date(2025, 1, 8),
        date(2025, 1, 9),
    ]
    return pd.DataFrame(
        {
            "ts_code": ["600000.SH"] * 6,
            "trade_date": dates,
            "close": [10.0, 10.1, 10.2, 10.4, 11.0, 10.4],
            "continuous_close": [10.0, 10.1, 10.2, 10.4, 11.0, 10.4],
            "__ma5": [9.9, 10.0, 10.1, 10.3, 10.7, 10.6],
            "__dif": [0.5, 0.5, 0.5, 0.5, 0.4, 0.2],
            "__dea": [0.3, 0.3, 0.3, 0.3, 0.3, 0.3],
            "__confirmed_macd_top_divergence": [
                False,
                False,
                False,
                False,
                macd_signal,
                False,
            ],
            "__volume_price_exhaustion": [
                False,
                False,
                False,
                False,
                volume_signal,
                False,
            ],
        }
    )


def _position(*, shares: int = 1_000, entry_date: date = date(2025, 1, 2)) -> Position:
    return Position(shares=shares, cost_amount=shares * 10.0, last_buy_date=entry_date)


def test_profit_protection_requires_eight_percent_peak_and_current_profit() -> None:
    frame = _exit_frame()
    frame.loc[4, ["close", "continuous_close"]] = 10.7
    rules = StagedExhaustionExitRules(ExitVariant.MACD, frame)
    bar = frame.iloc[-2]

    assert rules.should_exit("600000.SH", bar.trade_date, _position(), bar) is None


def test_staged_exit_advances_only_after_position_shares_decrease() -> None:
    frame = _exit_frame()
    rules = StagedExhaustionExitRules(ExitVariant.MACD, frame)
    position = _position()
    signal_bar = frame.iloc[-2]

    first = rules.should_exit("600000.SH", signal_bar.trade_date, position, signal_bar)
    assert first == ExitAction("macd_top_divergence_stage1", 1 / 3)
    assert rules.should_exit("600000.SH", signal_bar.trade_date, position, signal_bar) is None

    reduced = _position(shares=700)
    reduced.cost_amount = 7_000.0
    stage2_bar = frame.iloc[-1]
    second = rules.should_exit("600000.SH", stage2_bar.trade_date, reduced, stage2_bar)
    assert second == ExitAction("ma5_macd_confirmation_stage2", 0.5)


def test_stage2_cannot_trigger_on_same_signal_date() -> None:
    frame = _exit_frame()
    frame.loc[4, "__ma5"] = 11.1
    frame.loc[4, "__dif"] = 0.2
    frame.loc[4, "__dea"] = 0.3
    rules = StagedExhaustionExitRules(ExitVariant.MACD, frame)
    position = _position()
    signal_bar = frame.iloc[-2]

    assert rules.should_exit("600000.SH", signal_bar.trade_date, position, signal_bar)
    reduced = _position(shares=700)
    reduced.cost_amount = 7_000.0
    assert rules.should_exit("600000.SH", signal_bar.trade_date, reduced, signal_bar) is None


def test_hard_stop_has_priority_over_partial_profit_signal() -> None:
    frame = _exit_frame()
    frame.loc[4, ["close", "continuous_close"]] = 9.3
    rules = StagedExhaustionExitRules(ExitVariant.MACD, frame)
    bar = frame.iloc[-2]

    assert rules.should_exit("600000.SH", bar.trade_date, _position(), bar) == ExitAction(
        "stop_loss", 1.0
    )


def test_single_signal_variants_do_not_respond_to_the_other_signal() -> None:
    volume_only = _exit_frame(macd_signal=False, volume_signal=True)
    macd_rules = StagedExhaustionExitRules(ExitVariant.MACD, volume_only)
    assert macd_rules.should_exit(
        "600000.SH", volume_only.iloc[-2].trade_date, _position(), volume_only.iloc[-2]
    ) is None

    macd_only = _exit_frame(macd_signal=True, volume_signal=False)
    volume_rules = StagedExhaustionExitRules(ExitVariant.VOLUME, macd_only)
    assert volume_rules.should_exit(
        "600000.SH", macd_only.iloc[-2].trade_date, _position(), macd_only.iloc[-2]
    ) is None


def test_union_variant_uses_volume_signal_and_new_entry_resets_state() -> None:
    frame = _exit_frame(macd_signal=False, volume_signal=True)
    rules = StagedExhaustionExitRules(ExitVariant.UNION, frame)
    first_position = _position()
    bar = frame.iloc[-2]

    assert rules.should_exit("600000.SH", bar.trade_date, first_position, bar) == ExitAction(
        "volume_price_exhaustion_stage1", 1 / 3
    )

    new_position = _position(entry_date=bar.trade_date)
    assert rules.should_exit("600000.SH", bar.trade_date, new_position, bar) == ExitAction(
        "volume_price_exhaustion_stage1", 1 / 3
    )


def test_baseline_variant_ignores_partial_profit_signals() -> None:
    frame = _exit_frame(macd_signal=True, volume_signal=True)
    rules = StagedExhaustionExitRules(ExitVariant.BASELINE, frame)
    bar = frame.iloc[-2]

    assert rules.should_exit("600000.SH", bar.trade_date, _position(), bar) is None


def test_d23_st_risk_exit_is_inherited_before_partial_profit_signals() -> None:
    frame = _exit_frame(macd_signal=True, volume_signal=True)
    frame.loc[4, "is_st_approx"] = True
    rules = StagedExhaustionExitRules(ExitVariant.UNION, frame)
    bar = frame.iloc[-2]

    assert rules.should_exit("600000.SH", bar.trade_date, _position(), bar) == ExitAction(
        "st_approx", 1.0
    )


def test_twentieth_holding_day_exits_full_position_before_partial_signal() -> None:
    dates = [date(2025, 1, 1) + timedelta(days=index) for index in range(20)]
    frame = pd.DataFrame(
        {
            "ts_code": ["600000.SH"] * 20,
            "trade_date": dates,
            "close": [11.0] * 20,
            "continuous_close": [11.0] * 20,
            "__ma5": [10.5] * 20,
            "__dif": [0.4] * 20,
            "__dea": [0.3] * 20,
            "__confirmed_macd_top_divergence": [False] * 19 + [True],
            "__volume_price_exhaustion": [False] * 20,
        }
    )
    rules = StagedExhaustionExitRules(ExitVariant.MACD, frame)
    position = _position(entry_date=dates[0])
    bar = frame.iloc[-1]

    assert rules.should_exit("600000.SH", bar.trade_date, position, bar) == ExitAction(
        "max_holding", 1.0
    )
