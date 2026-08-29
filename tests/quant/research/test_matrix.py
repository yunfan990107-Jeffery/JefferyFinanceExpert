from __future__ import annotations

from datetime import date

from core.quant.contracts import Fill, OrderSide
from core.quant.research.matrix import (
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
    assert all(item.execution.fill_at == "same_close" for item in matrix)


def test_every_non_empty_buy_factor_combination_is_present() -> None:
    combinations = {
        tuple(sorted(factor.name for factor in item.factors))
        for item in strategy_matrix()
    }
    assert len(combinations) == 7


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
