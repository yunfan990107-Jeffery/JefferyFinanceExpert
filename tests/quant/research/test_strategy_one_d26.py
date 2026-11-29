"""D26 市场/行业条件化退出研究测试。"""

from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path

import pandas as pd
import pytest

from core.quant.engine.costs import CostModel
from core.quant.research.strategy_one_d26 import (
    D26_CANDIDATES,
    build_case_rows,
    build_comparison,
    build_decision_panel,
    prepare_context_frames,
    run_study,
    select_d26_candidate,
)


def _zero_costs() -> CostModel:
    return CostModel(
        commission_rate=0.0,
        min_commission=0.0,
        stamp_duty_rate=0.0,
        transfer_fee_rate=0.0,
        slippage_rate=0.0,
    )


def _frames() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    dates = [date(2024, 1, 2) + timedelta(days=index) for index in range(25)]
    closes = [11.0] * 20 + [12.0, 10.8, 10.7, 10.6, 10.5]
    opens = [11.0] * 19 + [10.0, 11.8, 10.8, 10.7, 10.6, 10.5]
    bars = pd.DataFrame(
        {
            "ts_code": "600000.SH",
            "trade_date": dates,
            "open": opens,
            "high": [value + 0.2 for value in opens],
            "low": [value - 0.2 for value in opens],
            "close": closes,
            "continuous_open": opens,
            "continuous_high": [value + 0.2 for value in closes],
            "continuous_low": [value - 0.2 for value in closes],
            "continuous_close": closes,
            "volume_shares": 1_000_000.0,
            "up_limit": [value * 1.1 for value in opens],
            "down_limit": [value * 0.9 for value in opens],
            "is_suspended": False,
        }
    )
    market = pd.DataFrame(
        {
            "trade_date": dates,
            "market_daily_return_ew": [0.01] * 21 + [-0.01] * 4,
            "above_ma20_ratio": [0.60] * 21 + [0.40] * 4,
        }
    )
    industry = pd.DataFrame(
        {
            "trade_date": dates,
            "index_code": "801010.SI",
            "quality_status": "ok",
            "industry_excess_return_5d": [0.01] * 21 + [-0.01] * 4,
            "industry_above_ma20_ratio": [0.60] * 21 + [0.40] * 4,
        }
    )
    membership = pd.DataFrame(
        {
            "trade_date": dates,
            "ts_code": "600000.SH",
            "index_code": "801010.SI",
        }
    )
    return bars, market, industry, membership


def test_candidate_set_and_context_lags_are_frozen() -> None:
    assert D26_CANDIDATES == (
        "stock_structure_only",
        "stock_plus_market_weak",
        "stock_plus_industry_weak",
        "stock_plus_sync_weak",
    )
    _, market, industry, _ = _frames()

    prepared_market, prepared_industry = prepare_context_frames(market, industry)

    assert prepared_market.iloc[21]["__market_above_ma20_lag5"] == pytest.approx(0.60)
    assert prepared_industry.iloc[21]["__industry_above_ma20_lag5"] == pytest.approx(0.60)


def test_decision_panel_requires_structure_and_attaches_point_in_time_context() -> None:
    bars, market, industry, membership = _frames()
    episodes = pd.DataFrame(
        {
            "ts_code": ["600000.SH"],
            "entry_date": [bars.iloc[19].trade_date],
            "exit_date": [bars.iloc[24].trade_date],
            "quantity_bought": [1000],
            "return_pct": [5.0],
            "entry_order_id": ["ord-1"],
        }
    )

    panel = build_decision_panel(
        episodes,
        bars,
        market,
        industry,
        membership,
        _zero_costs(),
    )

    assert len(panel) == 3
    first = panel.iloc[0]
    assert first["signal_date"] == bars.iloc[21].trade_date
    assert first["peak_runup_pct"] == pytest.approx(20.0)
    assert first["peak_drawdown_pct"] == pytest.approx(10.0)
    assert first["stock_below_ma20"]
    assert first["market_weak"]
    assert first["industry_weak"]
    assert all(bool(first[name]) for name in D26_CANDIDATES)
    assert first["execution_date"] == bars.iloc[22].trade_date


def _comparison_row(candidate_id: str) -> dict[str, float | str]:
    row: dict[str, float | str] = {"candidate_id": candidate_id}
    for segment, count in (("discovery", 20), ("confirmation", 10)):
        row.update(
            {
                f"{segment}_event_count": count,
                f"{segment}_average_advantage_pct": 2.0,
                f"{segment}_median_advantage_pct": 1.0,
                f"{segment}_positive_advantage_rate": 0.60,
                f"{segment}_advantage_q10_pct": -5.0,
                f"{segment}_right_tail_harm_count": 0,
            }
        )
    return row


def test_selection_rejects_candidate_that_harms_a_super_winner() -> None:
    rows = [_comparison_row(name) for name in D26_CANDIDATES]
    rows[0]["discovery_average_advantage_pct"] = 5.0
    rows[0]["discovery_right_tail_harm_count"] = 1
    rows[1]["discovery_average_advantage_pct"] = 4.0

    decision = select_d26_candidate(rows)

    assert decision["discovery_candidate"] == "stock_plus_market_weak"
    assert decision["selected_candidate"] == "stock_plus_market_weak"


def test_comparison_counts_right_tail_harm() -> None:
    events = pd.DataFrame(
        {
            "candidate_id": ["stock_structure_only"] * 3,
            "signal_date": [date(2019, 1, 2)] * 3,
            "early_exit_advantage_pct": [-25.0, 2.0, 4.0],
            "execution_delay_sessions": [1, 1, 1],
            "baseline_return_pct": [80.0, 60.0, 10.0],
        }
    )

    comparison = build_comparison(events)
    row = comparison.iloc[0]

    assert row["discovery_right_tail_event_count"] == 2
    assert row["discovery_right_tail_harm_count"] == 1


def test_case_rows_support_d26_candidate_names() -> None:
    events = pd.DataFrame(
        {
            "candidate_id": ["stock_structure_only"] * 3,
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


def test_run_study_rejects_invalid_d24_manifest_before_database(
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "status": "complete",
                "audit": {
                    "passed": False,
                    "decisions": {"official_strategy": "recent_cohort_any_loss_cap5"},
                },
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="D24 manifest"):
        run_study(output=tmp_path / "out", d24_manifest=manifest)
