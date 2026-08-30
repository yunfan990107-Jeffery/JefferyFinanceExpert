from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from core.quant.contracts import Fill, OrderSide
from core.quant.engine.corporate_actions import CorporateActionEvent
from core.quant.research.matrix import (
    ENGINE_BAR_COLUMNS,
    _write_event_readme,
    closed_episode_rows,
    closed_trade_rows,
    count_entry_signals,
    event_metrics,
    research_mode,
    strategy_matrix,
    write_strategy_snapshots,
)
from core.quant.strategy.loader import load_strategy


def test_matrix_contains_exactly_seven_standard_and_four_ultrashort_runs() -> None:
    matrix = strategy_matrix()

    assert len(matrix) == 11
    assert len({item.strategy_id for item in matrix}) == 11
    assert sum(item.exit_profile == "zg_standard_v2" for item in matrix) == 7
    assert sum(
        item.exit_profile == "zg_brick_ultrashort_v2" for item in matrix
    ) == 4
    assert all(item.execution.fill_at == "next_open" for item in matrix)


def test_every_non_empty_buy_factor_combination_is_present() -> None:
    combinations = {
        tuple(sorted(factor.name for factor in item.factors))
        for item in strategy_matrix()
    }
    assert len(combinations) == 7


def test_matrix_uses_b1_v2_entry_filter() -> None:
    b1_specs = [
        spec
        for spec in strategy_matrix()
        if any(factor.name.startswith("zg.b1") for factor in spec.factors)
    ]

    assert b1_specs
    assert all(
        any(factor.name == "zg.b1.v2" for factor in spec.factors)
        for spec in b1_specs
    )
    assert all(
        "zg.b1.v2.entry_hit" in spec.model_dump_json()
        for spec in b1_specs
    )


@pytest.mark.parametrize(
    "path",
    [
        "config/quant/strategies/zg_b1_only_v2.json",
        "config/quant/strategies/zg_combo_v2.json",
    ],
)
def test_v2_strategy_configs_use_b1_v2(path: str) -> None:
    spec = load_strategy(path)

    assert any(factor.name == "zg.b1.v2" for factor in spec.factors)
    assert "zg.b1.v2.entry_hit" in spec.model_dump_json()


def test_matrix_market_view_keeps_volume_for_capacity_checks() -> None:
    assert "volume_shares" in ENGINE_BAR_COLUMNS


def test_snapshots_are_valid_and_loadable(tmp_path) -> None:
    paths = write_strategy_snapshots(tmp_path)

    assert len(paths) == 11
    for path in paths:
        assert load_strategy(path).strategy_id == path.parent.name


def test_closed_trade_rows_pairs_partial_exits_fifo_and_keeps_reason() -> None:
    fills = [
        Fill("b", "600000.SH", OrderSide.BUY, date(2024, 1, 2), 200, 10.0, 5.0, 0.0, 0.02, 0.0, "entry"),
        Fill("s1", "600000.SH", OrderSide.SELL, date(2024, 1, 5), 100, 11.0, 5.0, 1.1, 0.02, 0.0, "s1_take_half"),
        Fill("s2", "600000.SH", OrderSide.SELL, date(2024, 1, 8), 100, 10.5, 5.0, 1.05, 0.02, 0.0, "bbi_break_confirmed"),
    ]

    rows = closed_trade_rows(fills)

    assert len(rows) == 2
    assert rows[0]["exit_reason"] == "s1_take_half"
    assert rows[1]["exit_reason"] == "bbi_break_confirmed"
    assert rows[0]["net_pnl"] < rows[0]["gross_pnl"]


def test_closed_episode_rows_merge_partial_exits_and_corporate_actions() -> None:
    fills = [
        Fill("b", "600000.SH", OrderSide.BUY, date(2024, 1, 2), 100, 10.0, 5.0, 0.0, 0.02, 0.0, "entry"),
        Fill("s1", "600000.SH", OrderSide.SELL, date(2024, 6, 12), 100, 5.0, 5.0, 0.25, 0.01, 0.0, "s1_take_half"),
        Fill("s2", "600000.SH", OrderSide.SELL, date(2024, 6, 13), 100, 5.0, 5.0, 0.25, 0.01, 0.0, "didi_stop"),
    ]
    actions = [
        CorporateActionEvent(
            ts_code="600000.SH",
            effective_date=date(2024, 6, 10),
            cash_amount=20.0,
            stock_shares=100,
        )
    ]

    rows = closed_episode_rows(fills, actions)

    assert len(rows) == 1
    assert rows[0]["exit_reason"] == "didi_stop"
    assert rows[0]["quantity_sold"] == 200
    assert rows[0]["net_pnl"] == pytest.approx(4.46)


def test_event_metrics_use_complete_episodes_and_net_profit() -> None:
    trades = [
        {"net_pnl": 100.0, "return_pct": 10.0, "holding_days": 2},
        {"net_pnl": -50.0, "return_pct": -5.0, "holding_days": 4},
        {"net_pnl": 0.0, "return_pct": 0.0, "holding_days": 6},
    ]

    metrics = event_metrics(trades, signal_count=5, buy_event_count=4)

    assert metrics["signal_count"] == 5.0
    assert metrics["buy_event_count"] == 4.0
    assert metrics["closed_event_count"] == 3.0
    assert metrics["event_win_rate"] == pytest.approx(1 / 3)
    assert 0.0 < metrics["event_win_rate_lower_bound"] < 1 / 3
    assert metrics["average_event_return"] == pytest.approx(5 / 3)
    assert metrics["median_event_return"] == 0.0
    assert metrics["event_profit_factor"] == 2.0
    assert metrics["average_holding_days"] == 4.0


def test_event_research_mode_removes_cross_stock_limit_with_fixed_notional() -> None:
    mode = research_mode("event")

    assert mode.initial_capital == 1_000_000_000_000.0
    assert mode.ignore_position_limit is True
    assert mode.fixed_entry_notional == 100_000.0


def test_portfolio_research_mode_preserves_existing_execution_defaults() -> None:
    mode = research_mode("portfolio")

    assert mode.initial_capital == 1_000_000.0
    assert mode.ignore_position_limit is False
    assert mode.fixed_entry_notional is None


def test_unknown_research_mode_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown research mode"):
        research_mode("unsupported")


def test_signal_count_excludes_factor_warmup_rows_before_sample_start() -> None:
    spec = next(
        item
        for item in strategy_matrix()
        if item.strategy_id == "b1__standard"
    )
    frame = pd.DataFrame(
        {
            "ts_code": ["600000.SH"] * 3,
            "trade_date": [
                date(2023, 12, 29),
                date(2024, 1, 2),
                date(2024, 1, 3),
            ],
            "zg.b1.v2.entry_hit": [True, True, False],
        }
    )

    assert count_entry_signals(spec, frame, date(2024, 1, 1)) == 1


def test_event_readme_handles_a_strategy_with_no_closed_events(tmp_path) -> None:
    comparison = {
        "strategy_id": "no-events",
        "signal_count": 0.0,
        "buy_event_count": 0.0,
        "closed_event_count": 0.0,
        "event_win_rate": None,
        "event_win_rate_lower_bound": None,
        "average_event_return": None,
        "median_event_return": None,
        "event_profit_factor": None,
    }

    _write_event_readme(
        tmp_path,
        [comparison],
        date(2024, 1, 1),
        date(2024, 12, 31),
    )

    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "闭合事件 0" in readme
    assert "胜率 无" in readme
    assert "平均收益 无" in readme
