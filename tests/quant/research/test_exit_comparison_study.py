"""双上五 v1 卖出策略同事件研究编排与统计测试。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from core.quant.engine.costs import CostModel
from core.quant.research.exit_comparison_study import (
    build_exit_event_cohort,
    build_paired_comparison,
    build_summary_rows,
    matched_benchmark_return,
    run_exit_variants,
    write_study_outputs,
)
from core.quant.research.exit_event_simulator import EXIT_VARIANTS, PRICE_PANELS, prepare_exit_frames


def _bars(periods: int = 50) -> pd.DataFrame:
    dates = pd.bdate_range("2024-01-02", periods=periods).date
    rows = []
    for code, offset in (("600000.SH", 0.0), ("000001.SZ", 1.0)):
        for index, day in enumerate(dates):
            close = 10.0 + offset + index * 0.02
            rows.append(
                {
                    "ts_code": code, "trade_date": day,
                    "open": close, "high": close * 1.01, "low": close * 0.99,
                    "close": close, "pre_close": close / 1.001,
                    "continuous_open": close, "continuous_high": close * 1.01,
                    "continuous_low": close * 0.99, "continuous_close": close,
                    "volume_shares": 10_000_000.0, "up_limit": close * 1.1,
                    "down_limit": close * 0.9, "is_tradable": True,
                    "is_entry_eligible": True, "is_st_approx": False,
                    "study_signal": index in {20, 21},
                }
            )
    return pd.DataFrame(rows)


def _zero_costs() -> CostModel:
    return CostModel(
        commission_rate=0.0,
        min_commission=0.0,
        stamp_duty_rate=0.0,
        transfer_fee_rate=0.0,
        slippage_rate=0.0,
        lot_size=100,
        max_volume_participation=1.0,
    )


def test_cohort_freezes_independent_complete_events() -> None:
    cohort, audit = build_exit_event_cohort(_bars(), cooldown_trading_days=20)
    assert len(cohort) == 2
    assert cohort["event_id"].is_unique
    assert audit["eligible_signal_count"] == 4
    assert audit["independent_event_count"] == 2


def test_run_variants_uses_identical_event_ids() -> None:
    bars = _bars()
    cohort, _ = build_exit_event_cohort(bars)
    outcomes, audit = run_exit_variants(prepare_exit_frames(bars), cohort, _zero_costs())
    assert len(outcomes) == len(cohort) * len(EXIT_VARIANTS) * len(PRICE_PANELS)
    sets = outcomes.groupby(["price_panel", "exit_variant"])["event_id"].apply(set)
    assert all(value == set(cohort["event_id"]) for value in sets)
    assert audit["variant_event_set_difference_count"] == 0


def test_summary_and_paired_comparison_join_by_event_id() -> None:
    outcomes = pd.DataFrame(
        [
            {"event_id": "a", "signal_date": date(2024, 1, 1), "price_panel": "same_close", "exit_variant": "fixed_h20", "net_return_pct": 1.0},
            {"event_id": "b", "signal_date": date(2024, 1, 2), "price_panel": "same_close", "exit_variant": "fixed_h20", "net_return_pct": -1.0},
            {"event_id": "b", "signal_date": date(2024, 1, 2), "price_panel": "same_close", "exit_variant": "ma_confirmed_break", "net_return_pct": 1.0},
            {"event_id": "a", "signal_date": date(2024, 1, 1), "price_panel": "same_close", "exit_variant": "ma_confirmed_break", "net_return_pct": 2.0},
        ]
    )
    summary = build_summary_rows(outcomes)
    assert next(row for row in summary if row["exit_variant"] == "fixed_h20" and row["sample_period"] == "full")["win_rate"] == pytest.approx(0.5)
    paired = build_paired_comparison(outcomes)
    row = next(row for row in paired if row["exit_variant"] == "ma_confirmed_break" and row["baseline_variant"] == "fixed_h20" and row["sample_period"] == "full")
    assert row["average_delta_pct"] == pytest.approx(1.5)


def test_benchmark_return_weights_partial_exit_dates() -> None:
    benchmark = pd.Series([100.0, 110.0, 120.0], index=pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"]))
    result = matched_benchmark_return(date(2024, 1, 2), [(date(2024, 1, 3), 0.3), (date(2024, 1, 4), 0.7)], benchmark)
    assert result == pytest.approx((0.3 * 0.10 + 0.7 * 0.20) * 100.0)


def test_write_outputs_creates_lightweight_artifacts(tmp_path: Path) -> None:
    result = {
        "outcomes": pd.DataFrame(), "summary_rows": [], "yearly_rows": [],
        "paired_rows": [], "exit_reason_rows": [], "right_tail_rows": [],
        "audit": {"variant_event_set_difference_count": 0}, "manifest": {},
    }
    write_study_outputs(tmp_path, result, persist_events=False)
    assert {"README.md", "summary.csv", "paired_comparison.csv", "yearly.csv", "exit_reason_summary.csv", "right_tail_diagnostics.csv", "VALIDATION.md", "run_manifest.json"} <= {path.name for path in tmp_path.iterdir()}
    assert "尾盘成交近似" in (tmp_path / "README.md").read_text(encoding="utf-8")
