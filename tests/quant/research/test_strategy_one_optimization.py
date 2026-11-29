from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from core.quant.contracts import OrderRequest, OrderSide
from core.quant.research.strategy_one_optimization import (
    EXIT_VARIANTS,
    NextOpenGapGuard,
    SELECTION_VARIANTS,
    add_candle_quality_features,
    apply_selection_variant,
    entry_gap_allowed,
    evaluate_upgrade_gates,
    exit_variant_params,
    select_stage_winner,
)


def test_candle_quality_features_use_only_same_day_ohlc() -> None:
    frame = pd.DataFrame(
        {
            "continuous_open": [10.0, 10.0, 10.0],
            "continuous_high": [11.0, 10.0, 12.0],
            "continuous_low": [9.0, 10.0, 8.0],
            "continuous_close": [10.5, 10.0, 11.0],
        }
    )

    result = add_candle_quality_features(frame)

    assert result.close_location.tolist()[0] == 0.75
    assert result.upper_shadow_ratio.tolist()[0] == 0.25
    assert np.isnan(result.close_location.iloc[1])
    assert np.isnan(result.upper_shadow_ratio.iloc[1])
    assert result.close_location.tolist()[2] == 0.75
    assert result.upper_shadow_ratio.tolist()[2] == 0.25


def _selection_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "raw_hit": [True, True, True, True, False],
            "cash_hit": [True, True, True, True, True],
            "low_breadth_hit": [False] * 5,
            "breadth_rebound_hit": [True, True, True, True, True],
            "factor_score": [0.9, 0.9, 0.9, 0.9, 1.0],
            "technical_score": [80.0, 70.0, 60.0, 50.0, 100.0],
            "volume_ratio_ma5": [1.2, 2.0, 1.4, 1.4, 1.3],
            "daily_return_pct": [2.0, 2.0, 6.0, 2.0, 2.0],
            "close_location": [0.8, 0.8, 0.8, 0.8, 0.9],
            "upper_shadow_ratio": [0.1, 0.1, 0.1, 0.1, 0.1],
            "distance_to_ma5_pct": [1.0] * 5,
            "days_since_cross": [0, 0, 0, 3, 0],
        }
    )


def test_selection_variants_only_remove_baseline_candidates() -> None:
    frame = _selection_frame()

    results = {
        variant: apply_selection_variant(frame, variant).entry_hit.tolist()
        for variant in SELECTION_VARIANTS
    }

    assert results["baseline_rank"] == [True, True, True, True, False]
    assert results["moderate_volume"] == [True, False, True, True, False]
    assert results["candle_quality"] == [True, True, False, True, False]
    assert results["fresh_combined"] == [True, False, False, False, False]
    for variant, hits in results.items():
        assert not any(hit and not raw for hit, raw in zip(hits, frame.raw_hit)), variant


def test_selection_variant_preserves_technical_ranking() -> None:
    result = apply_selection_variant(_selection_frame(), "fresh_combined")

    assert result.rank_score.tolist() == [80.0, 70.0, 60.0, 50.0, 100.0]


def test_next_open_gap_guard_uses_only_signal_close_and_open() -> None:
    assert not entry_gap_allowed(10.0, 9.60)
    assert entry_gap_allowed(10.0, 9.80)
    assert entry_gap_allowed(10.0, 10.10)
    assert not entry_gap_allowed(10.0, 10.30)
    assert not entry_gap_allowed(np.nan, 10.0)
    assert not entry_gap_allowed(10.0, np.nan)
    assert not entry_gap_allowed(0.0, 10.0)


def test_gap_guard_filters_buy_orders_but_preserves_exits() -> None:
    signal_day = date(2024, 1, 2)
    execution_day = date(2024, 1, 3)
    buy_ok = OrderRequest(
        "buy-ok", "600000.SH", OrderSide.BUY,
        signal_day, execution_day, 100,
    )
    buy_gap = OrderRequest(
        "buy-gap", "600001.SH", OrderSide.BUY,
        signal_day, execution_day, 100,
    )
    sell = OrderRequest(
        "sell", "600002.SH", OrderSide.SELL,
        signal_day, execution_day, 100,
    )

    class Market:
        def bar(self, day, code):
            values = {
                (signal_day, "600000.SH"): {"close": 10.0},
                (execution_day, "600000.SH"): {"open": 10.1},
                (signal_day, "600001.SH"): {"close": 10.0},
                (execution_day, "600001.SH"): {"open": 10.3},
            }
            return values.get((day, code))

    guard = NextOpenGapGuard(
        lambda *_: [buy_ok, buy_gap, sell],
        [signal_day, execution_day],
    )

    accepted = guard(signal_day, object(), Market())

    assert [order.order_id for order in accepted] == ["buy-ok", "sell"]
    assert guard.rejections == [{
        "signal_date": signal_day,
        "execution_date": execution_day,
        "ts_code": "600001.SH",
        "reason": "gap_guard",
    }]


def test_exit_candidates_are_limited_and_keep_ma20_disabled() -> None:
    assert set(EXIT_VARIANTS) == {
        "hold15_stop7",
        "hold20_stop5",
        "hold20_stop7",
        "hold20_stop10",
        "hold30_stop7",
        "hold20_stop7_trail10_5",
    }
    assert exit_variant_params("hold15_stop7")["max_holding_days"] == 15
    assert exit_variant_params("hold20_stop5")["stop_loss_pct"] == 0.05
    assert exit_variant_params("hold20_stop10")["stop_loss_pct"] == 0.10
    assert exit_variant_params("hold30_stop7")["max_holding_days"] == 30
    trailing = exit_variant_params("hold20_stop7_trail10_5")
    assert trailing["trailing_activate_pct"] == 0.10
    assert trailing["trailing_drawdown_pct"] == 0.05
    assert all(
        exit_variant_params(candidate)["ma20_break_days"] == 10_000
        for candidate in EXIT_VARIANTS
    )


def test_stage_winner_rejects_candidates_without_positive_both_segments() -> None:
    rows = [
        {
            "candidate_id": "baseline",
            "discovery_average_event_return": 0.6,
            "confirmation_average_event_return": 0.7,
            "confirmation_event_profit_factor": 1.2,
        },
        {
            "candidate_id": "discovery_only",
            "discovery_average_event_return": 1.5,
            "confirmation_average_event_return": -0.1,
            "confirmation_event_profit_factor": 2.0,
        },
        {
            "candidate_id": "confirmation_only",
            "discovery_average_event_return": -0.1,
            "confirmation_average_event_return": 1.5,
            "confirmation_event_profit_factor": 2.0,
        },
    ]

    decision = select_stage_winner(rows, baseline_id="baseline")

    assert decision["winner_id"] == "baseline"
    assert decision["rejections"] == {
        "confirmation_only": ["discovery_not_positive"],
        "discovery_only": ["confirmation_not_positive"],
    }


def test_stage_winner_breaks_equal_scores_by_candidate_id() -> None:
    common = {
        "discovery_average_event_return": 0.5,
        "confirmation_average_event_return": 1.0,
        "confirmation_event_profit_factor": 1.5,
    }
    rows = [
        {"candidate_id": "baseline", **common},
        {"candidate_id": "z_candidate", **common},
        {"candidate_id": "a_candidate", **common},
    ]

    decision = select_stage_winner(rows, baseline_id="baseline")

    assert decision["winner_id"] == "a_candidate"


def _upgrade_candidate() -> dict[str, float | int]:
    return {
        "annualized_return": 0.08,
        "max_drawdown": 0.20,
        "profit_factor": 1.4,
        "oos_average_event_return": 0.8,
        "oos_event_profit_factor": 1.3,
        "oos_closed_event_count": 120,
        "positive_years_2021_2026": 5,
        "final_average_event_return": 0.4,
        "sharpe": 0.70,
    }


def test_upgrade_gates_require_absolute_and_d17_relative_quality() -> None:
    baseline = {
        "annualized_return": 0.089,
        "max_drawdown": 0.214,
        "profit_factor": 1.71,
        "sharpe": 0.61,
    }

    result = evaluate_upgrade_gates(_upgrade_candidate(), baseline)

    assert result["passed"] is True
    assert all(result["gates"].values())


def test_upgrade_gates_reject_each_missing_quality_dimension() -> None:
    baseline = {
        "annualized_return": 0.10,
        "max_drawdown": 0.20,
        "profit_factor": 1.40,
        "sharpe": 0.70,
    }
    failures = {
        "annualized_return": 0.049,
        "max_drawdown": 0.251,
        "profit_factor": 1.19,
        "oos_average_event_return": 0.5,
        "oos_event_profit_factor": 1.09,
        "oos_closed_event_count": 99,
        "positive_years_2021_2026": 4,
        "final_average_event_return": 0.0,
    }
    for field, bad_value in failures.items():
        candidate = _upgrade_candidate()
        candidate[field] = bad_value
        assert evaluate_upgrade_gates(candidate, baseline)["passed"] is False, field

    no_improvement = _upgrade_candidate()
    no_improvement.update({
        "annualized_return": 0.09,
        "max_drawdown": 0.19,
        "profit_factor": 1.45,
        "sharpe": 0.74,
    })
    strong_baseline = {
        "annualized_return": 0.10,
        "max_drawdown": 0.16,
        "profit_factor": 1.40,
        "sharpe": 0.70,
    }
    assert evaluate_upgrade_gates(no_improvement, strong_baseline)["passed"] is False

    return_loss = _upgrade_candidate()
    return_loss["annualized_return"] = 0.079
    assert evaluate_upgrade_gates(return_loss, baseline)["passed"] is False
