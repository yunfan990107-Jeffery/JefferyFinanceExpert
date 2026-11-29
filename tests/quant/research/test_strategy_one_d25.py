"""D25 episode 面板、标签、选择与审计测试。"""

from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path

import pandas as pd
import pytest

from core.quant.engine.costs import CostModel
from core.quant.research.strategy_one_d25 import (
    build_audit,
    build_case_rows,
    build_comparison,
    build_decision_panel,
    early_exit_label,
    first_signal_events,
    run_study,
    select_d25_candidate,
    summarize_signal_events,
)
from core.quant.research.strategy_one_d25_signals import EXIT_SIGNAL_CANDIDATES
from core.quant.research.strategy_one_d25_signals import prepare_exit_signal_frame


def _zero_costs() -> CostModel:
    return CostModel(
        commission_rate=0.0,
        min_commission=0.0,
        stamp_duty_rate=0.0,
        transfer_fee_rate=0.0,
        slippage_rate=0.0,
    )


def _execution_frame() -> pd.DataFrame:
    count = 8
    opens = [10.0, 10.2, 10.5, 10.8, 9.5, 11.0, 10.6, 10.0]
    frame = pd.DataFrame(
        {
            "trade_date": [date(2024, 1, 2) + timedelta(days=i) for i in range(count)],
            "open": opens,
            "high": [value + 0.2 for value in opens],
            "low": [value - 0.2 for value in opens],
            "close": opens,
            "continuous_open": opens,
            "up_limit": [value * 1.1 for value in opens],
            "down_limit": [value * 0.9 for value in opens],
            "is_suspended": [False] * count,
        }
    )
    frame.loc[3, "is_suspended"] = True
    frame.loc[4, "down_limit"] = frame.loc[4, "open"]
    return frame


def test_early_exit_label_waits_for_first_sellable_open() -> None:
    label = early_exit_label(
        _execution_frame(),
        signal_index=2,
        exit_index=7,
        entry_index=0,
        quantity_bought=1000,
        costs=_zero_costs(),
    )

    assert label["execution_available"]
    assert label["execution_date"] == date(2024, 1, 7)
    assert label["partial_quantity"] == 300
    assert label["early_exit_advantage_pct"] == pytest.approx(10.0)


def test_early_exit_label_does_not_cross_baseline_exit_date() -> None:
    frame = _execution_frame()
    frame.loc[3:7, "is_suspended"] = True

    label = early_exit_label(
        frame,
        signal_index=2,
        exit_index=7,
        entry_index=0,
        quantity_bought=1000,
        costs=_zero_costs(),
    )

    assert not label["execution_available"]
    assert label["execution_date"] is None
    assert pd.isna(label["early_exit_advantage_pct"])


def test_early_exit_label_uses_continuous_prices_across_split() -> None:
    frame = _execution_frame()
    frame.loc[3:, ["open", "high", "low", "close", "up_limit", "down_limit"]] /= 2
    frame.loc[3, "is_suspended"] = False
    frame.loc[4, "down_limit"] = frame.loc[4, "open"] - 1.0
    frame.loc[3, "continuous_open"] = 11.0
    frame.loc[7, "continuous_open"] = 10.0

    label = early_exit_label(
        frame,
        signal_index=2,
        exit_index=7,
        entry_index=0,
        quantity_bought=1000,
        costs=_zero_costs(),
    )

    assert label["execution_date"] == frame.loc[3, "trade_date"]
    assert label["early_exit_advantage_pct"] == pytest.approx(10.0)


def _panel_bars() -> pd.DataFrame:
    closes = [10.0, 10.5, 11.0, 11.2, 11.0, 10.8, 10.5, 10.0]
    frame = _execution_frame()
    frame["ts_code"] = "600000.SH"
    frame["continuous_close"] = closes
    frame["continuous_high"] = [value + 0.2 for value in closes]
    frame["continuous_low"] = [value - 0.2 for value in closes]
    frame["volume_shares"] = 1_000_000.0
    frame["is_suspended"] = False
    frame["down_limit"] = frame["open"] * 0.9
    return prepare_exit_signal_frame(frame)


def test_build_decision_panel_uses_only_active_profitable_pre_exit_dates() -> None:
    bars = _panel_bars()
    episodes = pd.DataFrame(
        {
            "ts_code": ["600000.SH"],
            "entry_date": [bars.iloc[0].trade_date.isoformat()],
            "exit_date": [bars.iloc[-1].trade_date.isoformat()],
            "quantity_bought": [1000],
            "entry_order_id": ["ord-1"],
        }
    )

    panel = build_decision_panel(episodes, bars, _zero_costs())

    assert panel.episode_id.nunique() == 1
    assert panel.signal_date.max() < bars.iloc[-1].trade_date
    assert panel.peak_runup_pct.min() >= 8.0
    assert panel.current_return_pct.min() > 0.0
    assert set(panel.columns).issuperset(
        {
            "peak_drawdown_4",
            "ma5_macd_bearish",
            "dif_decay_3",
            "distribution_cluster_2of5",
            "early_exit_advantage_pct",
        }
    )


def test_first_signal_events_keeps_one_row_per_episode_and_candidate() -> None:
    panel = pd.DataFrame(
        {
            "episode_id": ["a", "a", "a", "b"],
            "signal_date": [
                date(2024, 1, 2),
                date(2024, 1, 3),
                date(2024, 1, 4),
                date(2024, 1, 2),
            ],
            "peak_drawdown_4": [False, True, True, True],
            "ma5_macd_bearish": [False, False, False, False],
            "dif_decay_3": [False, False, False, False],
            "distribution_cluster_2of5": [False, False, False, False],
        }
    )

    events = first_signal_events(panel)

    assert len(events) == 2
    assert events.loc[events.episode_id.eq("a"), "signal_date"].item() == date(
        2024, 1, 3
    )


def test_summarize_signal_events_reports_advantage_distribution() -> None:
    events = pd.DataFrame(
        {
            "early_exit_advantage_pct": [-2.0, 0.0, 2.0, 4.0],
            "execution_available": [True, True, True, True],
            "execution_delay_sessions": [1, 1, 2, 2],
        }
    )

    summary = summarize_signal_events(events)

    assert summary["event_count"] == 4
    assert summary["average_advantage_pct"] == pytest.approx(1.0)
    assert summary["median_advantage_pct"] == pytest.approx(1.0)
    assert summary["positive_advantage_rate"] == pytest.approx(0.5)
    assert summary["advantage_q10_pct"] == pytest.approx(-1.4)
    assert summary["advantage_q90_pct"] == pytest.approx(3.4)
    assert summary["average_execution_delay_sessions"] == pytest.approx(1.5)
    assert summary["unavailable_count"] == 0


def _selection_row(candidate_id: str) -> dict[str, float | str]:
    return {
        "candidate_id": candidate_id,
        "discovery_event_count": 25,
        "discovery_average_advantage_pct": 1.0,
        "discovery_median_advantage_pct": 0.5,
        "discovery_positive_advantage_rate": 0.55,
        "discovery_advantage_q10_pct": -5.0,
        "confirmation_event_count": 15,
        "confirmation_average_advantage_pct": 0.8,
        "confirmation_median_advantage_pct": 0.3,
        "confirmation_positive_advantage_rate": 0.53,
        "final_average_advantage_pct": -99.0,
    }


def test_selection_uses_discovery_ranking_then_validates_only_winner() -> None:
    rows = [_selection_row(name) for name in EXIT_SIGNAL_CANDIDATES]
    rows[1]["discovery_average_advantage_pct"] = 2.0
    rows[2]["confirmation_average_advantage_pct"] = 99.0

    decision = select_d25_candidate(rows)

    assert decision["discovery_candidate"] == "ma5_macd_bearish"
    assert decision["selected_candidate"] == "ma5_macd_bearish"
    assert decision["confirmation"]["passed"]
    assert decision["portfolio_backtest_allowed"]


def test_confirmation_failure_cannot_be_replaced_by_another_candidate() -> None:
    rows = [_selection_row(name) for name in EXIT_SIGNAL_CANDIDATES]
    rows[0]["discovery_average_advantage_pct"] = 3.0
    rows[0]["confirmation_median_advantage_pct"] = -0.01
    rows[1]["confirmation_average_advantage_pct"] = 100.0

    decision = select_d25_candidate(rows)

    assert decision["discovery_candidate"] == "peak_drawdown_4"
    assert decision["selected_candidate"] is None
    assert not decision["portfolio_backtest_allowed"]


def test_no_discovery_candidate_when_any_frozen_gate_fails() -> None:
    rows = [_selection_row(name) for name in EXIT_SIGNAL_CANDIDATES]
    rows[0]["discovery_event_count"] = 19
    rows[1]["discovery_average_advantage_pct"] = 0.0
    rows[2]["discovery_median_advantage_pct"] = -0.01
    rows[3]["discovery_positive_advantage_rate"] = 0.49

    decision = select_d25_candidate(rows)

    assert decision["discovery_candidate"] is None
    assert not decision["portfolio_backtest_allowed"]


def test_audit_requires_unique_events_fixed_candidates_and_valid_dates() -> None:
    comparison = pd.DataFrame(
        {"candidate_id": list(EXIT_SIGNAL_CANDIDATES)}
    )
    events = pd.DataFrame(
        {
            "candidate_id": ["peak_drawdown_4"],
            "episode_id": ["episode-1"],
            "signal_date": [date(2024, 1, 2)],
            "execution_date": [date(2024, 1, 3)],
            "baseline_exit_date": [date(2024, 1, 4)],
        }
    )
    decision = {
        "discovery_candidate": None,
        "selected_candidate": None,
        "portfolio_backtest_allowed": False,
    }
    outputs = {
        "decision_panel.parquet",
        "signal_events.csv",
        "comparison.csv",
        "stage_decisions.json",
        "cases.csv",
        "audit.json",
        "manifest.json",
        "analysis.md",
    }

    audit = build_audit(
        comparison,
        events,
        decision,
        outputs,
        input_hashes_valid=True,
    )

    assert audit["passed"]
    duplicated = pd.concat([events, events], ignore_index=True)
    assert not build_audit(
        comparison,
        duplicated,
        decision,
        outputs,
        input_hashes_valid=True,
    )["passed"]


def test_run_study_rejects_invalid_d24_manifest_before_opening_database(
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "status": "complete",
                "audit": {
                    "passed": True,
                    "decisions": {"official_strategy": "wrong-strategy"},
                },
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="D24 manifest"):
        run_study(output=tmp_path / "out", d24_manifest=manifest)


def test_build_comparison_freezes_full_and_segment_statistics() -> None:
    rows: list[dict[str, object]] = []
    segment_dates = (
        date(2019, 1, 2),
        date(2022, 1, 2),
        date(2025, 1, 2),
    )
    for candidate_index, candidate_id in enumerate(EXIT_SIGNAL_CANDIDATES):
        for segment_index, signal_date in enumerate(segment_dates):
            rows.append(
                {
                    "candidate_id": candidate_id,
                    "signal_date": signal_date,
                    "early_exit_advantage_pct": float(
                        candidate_index + segment_index
                    ),
                    "execution_delay_sessions": 1,
                }
            )

    comparison = build_comparison(pd.DataFrame(rows))

    assert comparison.candidate_id.tolist() == list(EXIT_SIGNAL_CANDIDATES)
    first = comparison.iloc[0]
    assert first["full_event_count"] == 3
    assert first["discovery_event_count"] == 1
    assert first["confirmation_event_count"] == 1
    assert first["final_event_count"] == 1
    assert first["final_average_advantage_pct"] == pytest.approx(2.0)


def test_build_case_rows_returns_best_worst_and_typical_per_candidate() -> None:
    events = pd.DataFrame(
        {
            "candidate_id": ["peak_drawdown_4"] * 3,
            "episode_id": ["a", "b", "c"],
            "ts_code": ["600000.SH", "600001.SH", "600002.SH"],
            "signal_date": [date(2024, 1, 2)] * 3,
            "execution_date": [date(2024, 1, 3)] * 3,
            "baseline_exit_date": [date(2024, 1, 5)] * 3,
            "early_exit_advantage_pct": [-2.0, 1.0, 8.0],
        }
    )

    cases = build_case_rows(events)

    assert cases.case_type.tolist() == ["best", "typical", "worst"]
    assert cases.loc[cases.case_type.eq("best"), "episode_id"].item() == "c"
    assert cases.loc[cases.case_type.eq("typical"), "episode_id"].item() == "b"
    assert cases.loc[cases.case_type.eq("worst"), "episode_id"].item() == "a"
