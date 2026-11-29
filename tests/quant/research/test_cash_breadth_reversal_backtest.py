from __future__ import annotations

import pandas as pd

from core.quant.research.cash_breadth_reversal_backtest import (
    _runtime_code_hashes,
    _strategy,
    apply_candidate_gate,
)


def test_candidate_gate_never_creates_a_signal_and_handles_missing_values() -> None:
    frame = pd.DataFrame(
        {
            "raw_hit": pd.Series([True, True, True, False], dtype="boolean"),
            "cash_hit": [True, False, None, True],
            "low_breadth_hit": [True, True, True, True],
            "breadth_rebound_hit": [True, True, False, True],
            "factor_score": [0.9, 0.8, None, 1.0],
            "technical_score": [50.0, 60.0, 70.0, 80.0],
        }
    )

    cash = apply_candidate_gate(frame, "cash_value")
    low = apply_candidate_gate(frame, "low_breadth")
    combined = apply_candidate_gate(frame, "cash_value_low_breadth")
    rebound = apply_candidate_gate(frame, "cash_value_breadth_rebound")
    rebound_technical = apply_candidate_gate(
        frame, "cash_value_breadth_rebound_technical"
    )

    assert cash.entry_hit.tolist() == [True, False, False, False]
    assert low.entry_hit.tolist() == [True, True, True, False]
    assert combined.entry_hit.tolist() == [True, False, False, False]
    assert rebound.entry_hit.tolist() == [True, False, False, False]
    assert rebound_technical.entry_hit.tolist() == [True, False, False, False]
    assert rebound_technical.rank_score.tolist() == [50.0, 60.0, 70.0, 80.0]
    assert cash.rank_score.iloc[0] == 0.9
    assert low.rank_score.tolist() == [50.0, 60.0, 70.0, 80.0]


def test_fixed20_mode_uses_neutralized_trend_risk_profile() -> None:
    spec, params = _strategy("fixed", "fixed20", max_positions=5)

    assert spec.exit_profile == "trend_risk_v1"
    assert params["max_holding_days"] == 20
    assert params["ma20_break_days"] == 10_000
    assert params["stop_loss_pct"] == 1.0
    assert spec.portfolio.max_positions == 5
    assert spec.portfolio.target_weight == 0.2

    _, stopped = _strategy("stopped", "fixed20_stop7")
    assert stopped["stop_loss_pct"] == 0.07
    assert stopped["max_holding_days"] == 20


def test_runtime_signature_includes_metric_and_execution_dependencies() -> None:
    hashes = _runtime_code_hashes()

    assert "analytics/metrics.py" in hashes
    assert "engine/backtest.py" in hashes
    assert "service.py" in hashes
    assert all(len(digest) == 64 for digest in hashes.values())
