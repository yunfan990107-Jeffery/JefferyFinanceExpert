"""D24 分批卖出研究的冻结候选、选择和晋级审计测试。"""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path

import pandas as pd
import pytest

from core.quant.contracts import Fill, OrderRequest, OrderSide
from core.quant.research.strategy_one_d24 import (
    D23_OFFICIAL_ID,
    D24_VARIANTS,
    _candidate_strategy_payload,
    _manifest_payload,
    build_audit,
    evaluate_d24_upgrade,
    partial_exit_leg_rows,
    run_study,
    select_d24_candidate,
    strategy_for_d24_variant,
)


def _d23_baseline() -> dict[str, float | str]:
    return {
        "candidate_id": "d23_baseline",
        "annualized_return": 0.166882,
        "max_drawdown": 0.205437,
        "sharpe": 1.159588,
        "profit_factor": 1.938047,
        "closed_event_count": 577,
        "discovery_closed_event_count": 311,
        "discovery_average_event_return": 3.0,
        "discovery_event_profit_factor": 2.0,
        "discovery_portfolio_annualized_return": 0.175,
        "discovery_portfolio_max_drawdown": 0.160,
        "discovery_portfolio_sharpe": 1.16,
        "confirmation_average_event_return": 3.25,
        "confirmation_portfolio_annualized_return": 0.142,
        "confirmation_portfolio_max_drawdown": 0.205,
        "confirmation_portfolio_sharpe": 1.12,
        "confirmation_event_profit_factor": 1.80,
        "final_average_event_return": 3.62,
        "positive_years_2021_2026": 6,
    }


def _candidate(candidate_id: str) -> dict[str, float | str]:
    return {
        "candidate_id": candidate_id,
        "annualized_return": 0.162,
        "max_drawdown": 0.19,
        "sharpe": 1.24,
        "profit_factor": 2.02,
        "closed_event_count": 570,
        "discovery_closed_event_count": 300,
        "discovery_stage1_fill_count": 10,
        "discovery_average_event_return": 3.1,
        "discovery_event_profit_factor": 2.05,
        "discovery_portfolio_annualized_return": 0.17,
        "discovery_portfolio_max_drawdown": 0.15,
        "discovery_portfolio_sharpe": 1.20,
        "confirmation_average_event_return": 3.3,
        "confirmation_portfolio_annualized_return": 0.15,
        "confirmation_portfolio_max_drawdown": 0.18,
        "confirmation_portfolio_sharpe": 1.20,
        "confirmation_event_profit_factor": 1.95,
        "final_average_event_return": 3.0,
        "positive_years_2021_2026": 6,
    }


def _selection_rows() -> list[dict[str, float | str]]:
    baseline = _d23_baseline()
    volume = _candidate("volume_exhaustion_staged")
    volume["discovery_portfolio_sharpe"] = 1.18
    macd = _candidate("macd_divergence_staged")
    macd["discovery_portfolio_sharpe"] = 1.25
    union = _candidate("union_staged")
    union.update(
        {
            "confirmation_portfolio_annualized_return": 0.16,
            "confirmation_portfolio_max_drawdown": 0.17,
            "confirmation_portfolio_sharpe": 1.30,
            "confirmation_event_profit_factor": 2.10,
        }
    )
    return [baseline, volume, macd, union]


def test_d24_candidates_and_strategy_are_frozen() -> None:
    assert D24_VARIANTS == (
        "d23_baseline",
        "volume_exhaustion_staged",
        "macd_divergence_staged",
        "union_staged",
    )
    spec = strategy_for_d24_variant("union_staged")
    assert spec.portfolio is not None
    assert spec.portfolio.max_positions == 10
    assert spec.portfolio.target_weight == pytest.approx(0.10)
    with pytest.raises(ValueError, match="unknown D24 variant"):
        strategy_for_d24_variant("unknown")


def test_selection_uses_discovery_then_strict_confirmation_comparison() -> None:
    decision = select_d24_candidate(_selection_rows(), _d23_baseline())

    assert decision["discovery_candidate"] == "macd_divergence_staged"
    assert decision["confirmation"]["union_strictly_better"]
    assert decision["selected_candidate"] == "union_staged"


def test_union_does_not_replace_discovery_winner_if_one_metric_is_not_better() -> None:
    rows = _selection_rows()
    rows[-1]["confirmation_portfolio_sharpe"] = rows[2][
        "confirmation_portfolio_sharpe"
    ]

    decision = select_d24_candidate(rows, _d23_baseline())

    assert not decision["confirmation"]["union_strictly_better"]
    assert decision["selected_candidate"] == "macd_divergence_staged"


def test_no_single_signal_candidate_means_d23_is_retained() -> None:
    rows = _selection_rows()
    rows[1]["discovery_portfolio_max_drawdown"] = 0.20
    rows[2]["discovery_portfolio_annualized_return"] = 0.10

    decision = select_d24_candidate(rows, _d23_baseline())

    assert decision["discovery_candidate"] is None
    assert decision["selected_candidate"] == "d23_baseline"
    assert decision["official_strategy"] == D23_OFFICIAL_ID


def test_inactive_candidate_cannot_win_discovery_by_copying_baseline_metrics() -> None:
    rows = _selection_rows()
    rows[1]["discovery_portfolio_max_drawdown"] = 0.20
    rows[2]["discovery_stage1_fill_count"] = 0

    decision = select_d24_candidate(rows, _d23_baseline())

    assert decision["discovery_candidate"] is None
    assert decision["official_strategy"] == D23_OFFICIAL_ID


def test_selection_requires_each_frozen_candidate_exactly_once() -> None:
    with pytest.raises(ValueError, match="frozen D24 candidates"):
        select_d24_candidate(_selection_rows()[:-1], _d23_baseline())
    duplicated = _selection_rows()
    duplicated[-1] = dict(duplicated[-2])
    with pytest.raises(ValueError, match="frozen D24 candidates"):
        select_d24_candidate(duplicated, _d23_baseline())


def test_upgrade_requires_every_frozen_gate() -> None:
    baseline = _d23_baseline()
    candidate = _candidate("macd_divergence_staged")
    passing = evaluate_d24_upgrade(candidate, baseline, confirmation_valid=True)
    assert passing["passed"]

    failures = {
        "annualized_return": float(baseline["annualized_return"]) * 0.95 - 1e-6,
        "max_drawdown": float(baseline["max_drawdown"]) + 1e-6,
        "sharpe": float(baseline["sharpe"]),
        "profit_factor": float(baseline["profit_factor"]),
        "closed_event_count": float(baseline["closed_event_count"]) * 0.85 - 1,
        "discovery_average_event_return": 0.0,
        "confirmation_average_event_return": 0.0,
        "final_average_event_return": 0.0,
        "positive_years_2021_2026": 4,
    }
    for field, value in failures.items():
        broken = dict(candidate)
        broken[field] = value
        assert not evaluate_d24_upgrade(
            broken, baseline, confirmation_valid=True
        )["passed"], field
    assert not evaluate_d24_upgrade(
        candidate, baseline, confirmation_valid=False
    )["passed"]


def test_audit_requires_candidates_baseline_decision_and_outputs() -> None:
    rows = pd.DataFrame({"candidate_id": list(D24_VARIANTS)})
    decision = {
        "selected_candidate": "union_staged",
        "upgrade": {"passed": True},
    }
    outputs = {
        "comparison.csv",
        "yearly.csv",
        "exit_reasons.csv",
        "partial_exit_legs.csv",
        "trigger_audit.csv",
        "stage_decisions.json",
        "audit.json",
        "manifest.json",
    }

    assert build_audit(rows, True, decision, outputs)["passed"]
    assert not build_audit(rows.iloc[:-1], True, decision, outputs)["passed"]
    assert not build_audit(rows, False, decision, outputs)["passed"]
    assert not build_audit(rows, True, decision, outputs - {"partial_exit_legs.csv"})[
        "passed"
    ]


def test_strategy_payload_and_manifest_freeze_d24_parameters() -> None:
    spec = strategy_for_d24_variant("union_staged")
    payload = _candidate_strategy_payload(spec, "union_staged")
    assert payload["d24_variant"] == "union_staged"
    assert payload["d24_exit_params"] == {
        "activation_runup": 0.08,
        "pivot_radius": 2,
        "prior_pivot_max_gap": 20,
        "volume_ratio": 1.5,
        "price_high_lookback": 20,
        "volume_lookback": 5,
        "max_stall_return_pct": 1.0,
        "max_close_location": 0.5,
        "max_holding_days": 20,
        "stop_loss_pct": 0.07,
    }

    manifest = _manifest_payload(
        start=date(2016, 1, 4),
        end=date(2026, 8, 27),
        database=Path("data/quant.duckdb"),
        database_version="v1",
        d23_manifest=Path("research/d23/manifest.json"),
        d23_manifest_sha256="d23-hash",
        candidate_cache=Path("data/candidates.parquet"),
        candidate_cache_sha256="cache-hash",
        runtime_code_files={"research/strategy_one_d24.py": "code-hash"},
        trigger_audit={"union_staged": {"stage1_orders": 2}},
        audit={"passed": True},
    )
    assert manifest["research_order"] == list(D24_VARIANTS)
    assert manifest["inputs"]["d23_manifest_sha256"] == "d23-hash"
    assert manifest["frozen_parameters"]["partial_fractions"] == [1 / 3, 1 / 2]
    assert manifest["trigger_audit"]["union_staged"]["stage1_orders"] == 2


def test_partial_exit_leg_rows_records_signal_fill_cost_and_cumulative_fraction() -> None:
    orders = [
        OrderRequest(
            order_id="sell-1",
            ts_code="600000.SH",
            side=OrderSide.SELL,
            signal_date=date(2024, 1, 8),
            target_date=date(2024, 1, 9),
            quantity=300,
            persistent=True,
            reason="volume_price_exhaustion_stage1",
        ),
        OrderRequest(
            order_id="sell-2",
            ts_code="600000.SH",
            side=OrderSide.SELL,
            signal_date=date(2024, 1, 10),
            target_date=date(2024, 1, 11),
            quantity=300,
            persistent=True,
            reason="ma5_macd_confirmation_stage2",
        ),
    ]
    fills = [
        Fill(
            order_id="buy-1",
            ts_code="600000.SH",
            side=OrderSide.BUY,
            trade_date=date(2024, 1, 2),
            quantity=900,
            price=10.0,
            commission=5.0,
            stamp_duty=0.0,
            transfer_fee=0.2,
            slippage=-1.0,
            reason="entry",
        ),
        Fill(
            order_id="sell-1",
            ts_code="600000.SH",
            side=OrderSide.SELL,
            trade_date=date(2024, 1, 9),
            quantity=300,
            price=11.0,
            commission=5.0,
            stamp_duty=3.3,
            transfer_fee=0.2,
            slippage=-1.0,
            reason="volume_price_exhaustion_stage1",
        ),
        Fill(
            order_id="sell-2",
            ts_code="600000.SH",
            side=OrderSide.SELL,
            trade_date=date(2024, 1, 11),
            quantity=300,
            price=10.8,
            commission=5.0,
            stamp_duty=3.24,
            transfer_fee=0.2,
            slippage=1.0,
            reason="ma5_macd_confirmation_stage2",
        ),
    ]

    rows = partial_exit_leg_rows("union_staged", fills, orders)

    assert [row["reason"] for row in rows] == [
        "volume_price_exhaustion_stage1",
        "ma5_macd_confirmation_stage2",
    ]
    assert rows[0]["signal_date"] == "2024-01-08"
    assert rows[0]["trade_date"] == "2024-01-09"
    assert rows[0]["total_fees"] == pytest.approx(9.5)
    assert rows[0]["cumulative_initial_fraction"] == pytest.approx(1 / 3)
    assert rows[1]["cumulative_initial_fraction"] == pytest.approx(2 / 3)


def test_run_study_rejects_nonofficial_d23_manifest(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps({"status": "complete", "audit": {"passed": True}}),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="select recent_cohort_any_loss_cap5"):
        run_study(output=tmp_path / "output", d23_manifest=manifest)
