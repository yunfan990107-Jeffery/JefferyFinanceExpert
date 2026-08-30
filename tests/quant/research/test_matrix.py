from __future__ import annotations

from datetime import date

import pytest

from core.quant.contracts import Fill, OrderSide
from core.quant.engine.corporate_actions import CorporateActionEvent
from core.quant.research.matrix import (
    ENGINE_BAR_COLUMNS,
    closed_episode_rows,
    closed_trade_rows,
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
