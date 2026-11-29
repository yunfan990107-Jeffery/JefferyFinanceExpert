from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from core.quant.contracts import OrderRequest, OrderSide
from core.quant.engine.portfolio import Position
from core.quant.research.strategy_one_d19 import (
    ADVANCER_Q80,
    MA60_Q40,
    MA60_Q60,
    MARKET_VARIANTS,
    Pure3221ExitRules,
    RegimePositionCap,
    _final_winner,
    _selection_winner,
    apply_market_variant,
    evaluate_d19_upgrade,
)
from core.quant.strategy.zg_exit import ExitAction


def _market_candidates() -> pd.DataFrame:
    return pd.DataFrame({
        "raw_hit": [True] * 5,
        "cash_hit": [True] * 5,
        "breadth_rebound_hit": [True, False, False, False, False],
        "technical_score": [50, 60, 70, 80, 90],
        "advancer_ratio": [0.2, ADVANCER_Q80, ADVANCER_Q80, 0.7, 0.9],
        "above_ma60_ratio": [0.2, MA60_Q40, MA60_Q60, 0.2, 0.7],
    })


def test_market_variants_are_frozen_and_d17_takes_precedence() -> None:
    frame = _market_candidates()
    expected = {
        "d17_baseline": [True, False, False, False, False],
        "union_low": [True, True, False, False, False],
        "union_low_mid_5slot": [True, True, True, False, False],
        "union_low_mid_10slot": [True, True, True, False, False],
    }

    for variant in MARKET_VARIANTS:
        result = apply_market_variant(frame, variant)
        assert result.entry_hit.tolist() == expected[variant]
        assert result.rank_score.tolist() == [50, 60, 70, 80, 90]
        assert bool(result.d17_market_day.iloc[0]) is True
        assert bool(result.strong_only_day.iloc[0]) is False


def test_market_variant_rejects_missing_point_in_time_fields() -> None:
    with pytest.raises(ValueError, match="advancer_ratio"):
        apply_market_variant(_market_candidates().drop(columns="advancer_ratio"), "union_low")


def _order(order_id: str, side: OrderSide, code: str) -> OrderRequest:
    day = date(2024, 1, 2)
    return OrderRequest(order_id, code, side, day, day + timedelta(days=1), 100)


def test_regime_cap_preserves_sells_and_counts_existing_positions() -> None:
    day = date(2024, 1, 2)
    orders = [_order("sell", OrderSide.SELL, "old"), *[
        _order(f"buy-{i}", OrderSide.BUY, f"new-{i}") for i in range(4)
    ]]
    wrapper = RegimePositionCap(lambda *_: orders, {day}, strong_only_cap=5)
    portfolio = SimpleNamespace(positions={
        f"held-{i}": Position(shares=100, cost_amount=1000) for i in range(3)
    })

    accepted = wrapper(day, portfolio, object())

    assert [order.order_id for order in accepted] == ["sell", "buy-0", "buy-1"]


def test_regime_cap_does_not_limit_normal_d17_day() -> None:
    day = date(2024, 1, 2)
    orders = [_order(f"buy-{i}", OrderSide.BUY, f"new-{i}") for i in range(7)]
    wrapper = RegimePositionCap(lambda *_: orders, set(), strong_only_cap=5)
    portfolio = SimpleNamespace(positions={
        f"held-{i}": Position(shares=100, cost_amount=1000) for i in range(3)
    })
    assert len(wrapper(day, portfolio, object())) == 7


def _bars(days: int = 25) -> pd.DataFrame:
    dates = [date(2024, 1, 1) + timedelta(days=i) for i in range(days)]
    return pd.DataFrame({
        "ts_code": ["600000.SH"] * days,
        "trade_date": dates,
        "close": [10.0] * days,
        "continuous_close": [10.0] * days,
        "is_st_approx": [False] * days,
    })


def _rules(bars: pd.DataFrame, stages: int) -> Pure3221ExitRules:
    return Pure3221ExitRules.for_test(bars, stage_count=stages)


def test_pure_3221_stages_are_incremental_and_not_repeated() -> None:
    bars = _bars()
    position = Position(shares=1000, cost_amount=10_000, last_buy_date=bars.iloc[0].trade_date)
    rules = _rules(bars, 3)
    bar = bars.iloc[5].copy()
    bar["close"] = 12.1
    first = rules.should_exit("600000.SH", bar.trade_date, position, bar)
    again = rules.should_exit("600000.SH", bar.trade_date, position, bar)
    assert first == ExitAction("pure_3221_stage_1", 0.30)
    assert again is None

    bar = bars.iloc[6].copy()
    bar["close"] = 13.6
    assert rules.should_exit("600000.SH", bar.trade_date, position, bar) == ExitAction(
        "pure_3221_stage_2", pytest.approx(2 / 7)
    )


def test_pure_3221_keeps_stop_and_day20_timeout() -> None:
    bars = _bars()
    entry = bars.iloc[0].trade_date
    position = Position(shares=1000, cost_amount=10_000, last_buy_date=entry)
    rules = _rules(bars, 3)
    stop_bar = bars.iloc[2].copy()
    stop_bar["close"] = 9.2
    assert rules.should_exit("600000.SH", stop_bar.trade_date, position, stop_bar) == ExitAction(
        "stop_loss", 1.0
    )

    rules = _rules(bars, 0)
    timeout_bar = bars.iloc[19]
    assert rules.should_exit(
        "600000.SH", timeout_bar.trade_date, position, timeout_bar
    ) == ExitAction("max_holding", 1.0)


def test_pure_3221_state_resets_for_new_entry() -> None:
    bars = _bars()
    rules = _rules(bars, 1)
    bar = bars.iloc[5].copy()
    bar["close"] = 12.1
    first = Position(shares=1000, cost_amount=10_000, last_buy_date=bars.iloc[0].trade_date)
    assert rules.should_exit("600000.SH", bar.trade_date, first, bar) is not None
    second = Position(shares=1000, cost_amount=10_000, last_buy_date=bars.iloc[4].trade_date)
    assert rules.should_exit("600000.SH", bar.trade_date, second, bar) is not None


def test_d19_upgrade_gate_is_strict() -> None:
    candidate = {
        "annualized_return": 0.10,
        "max_drawdown": 0.25,
        "sharpe": 0.65,
        "profit_factor": 1.50,
        "positive_years_2021_2026": 5,
        "oos_closed_event_count": 150,
    }
    baseline = {"sharpe": 0.6142513133505221}
    result = evaluate_d19_upgrade(candidate, baseline)
    assert result["passed"] is True

    for key, value in {
        "annualized_return": 0.0999,
        "max_drawdown": 0.2501,
        "sharpe": 0.6499,
        "profit_factor": 1.4999,
        "positive_years_2021_2026": 4,
        "oos_closed_event_count": 99,
    }.items():
        failed = dict(candidate)
        failed[key] = value
        assert evaluate_d19_upgrade(failed, baseline)["passed"] is False


def test_selection_winner_prioritizes_confirmation_return_before_profit_factor() -> None:
    common = {
        "discovery_average_event_return": 1.0,
        "confirmation_portfolio_max_drawdown": 0.20,
        "confirmation_closed_event_count": 200,
    }
    rows = [
        {
            **common,
            "candidate_id": "high_pf",
            "confirmation_portfolio_annualized_return": 0.08,
            "confirmation_average_event_return": 1.5,
            "confirmation_event_profit_factor": 2.0,
        },
        {
            **common,
            "candidate_id": "high_return",
            "confirmation_portfolio_annualized_return": 0.10,
            "confirmation_average_event_return": 2.0,
            "confirmation_event_profit_factor": 1.6,
        },
    ]

    assert _selection_winner(rows)["candidate_id"] == "high_return"


def test_final_winner_prefers_return_after_all_candidates_pass_strict_gates() -> None:
    baseline = {"sharpe": 0.61}
    common = {
        "max_drawdown": 0.20,
        "profit_factor": 1.60,
        "positive_years_2021_2026": 5,
        "oos_closed_event_count": 200,
    }
    high_return = {
        **common,
        "candidate_id": "high_return",
        "annualized_return": 0.12,
        "sharpe": 0.70,
    }
    tiny_sharpe_edge = {
        **common,
        "candidate_id": "tiny_sharpe_edge",
        "annualized_return": 0.115,
        "sharpe": 0.701,
    }

    selected, result = _final_winner([tiny_sharpe_edge, high_return], baseline)

    assert selected["candidate_id"] == "high_return"
    assert result["passed"] is True
