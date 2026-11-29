from __future__ import annotations

import pandas as pd
import pytest

from core.quant.research.core_reversal_filter import (
    SIGNAL_IDS,
    analyze_filtered_events,
    quality_percentiles_valid,
    score_panel,
)


def test_score_panel_applies_frozen_directions_within_date_and_industry() -> None:
    day = pd.Timestamp("2026-01-05")
    rows = []
    for value in range(1, 11):
        rows.append(
            {
                "ts_code": f"6000{value:02d}.SH",
                "trade_date": day,
                "industry": "I1",
                "return_10": float(value),
                "recent_volume_spike": float(value),
                "gap_pct": float(11 - value),
                "body_pct": float(value),
            }
        )
    frame = pd.DataFrame(rows)

    result = score_panel(frame)

    assert result.loc[0, "valid_components"] == 4
    assert result.loc[0, "quality_percentile"] == pytest.approx(1.0)
    assert result.loc[9, "quality_percentile"] == pytest.approx(0.1)
    assert bool(result.loc[0, "quality_hit"])
    assert not bool(result.loc[9, "quality_hit"])


def test_score_requires_at_least_three_valid_components() -> None:
    frame = pd.DataFrame(
        {
            "ts_code": ["600000.SH", "600001.SH"],
            "trade_date": pd.to_datetime(["2026-01-05"] * 2),
            "industry": ["I1", "I1"],
            "return_10": [1.0, 2.0],
            "recent_volume_spike": [1.0, 2.0],
            "gap_pct": [1.0, 2.0],
            "body_pct": [None, None],
        }
    )
    frame.loc[1, "gap_pct"] = None

    result = score_panel(frame)

    assert result.loc[0, "valid_components"] == 3
    assert pd.notna(result.loc[0, "core_score"])
    assert result.loc[1, "valid_components"] == 2
    assert pd.isna(result.loc[1, "core_score"])


def test_event_analysis_requires_absolute_matched_and_incremental_quality() -> None:
    dates = []
    for year in range(2021, 2027):
        dates.extend(pd.bdate_range(f"{year}-01-04", periods=20))
    rows = []
    for signal_id in SIGNAL_IDS:
        for index, when in enumerate(dates):
            high_return = 3.0 if index % 2 == 0 else -1.0
            rows.extend(
                [
                    {
                        "signal_id": signal_id,
                        "signal_date": when,
                        "ts_code": f"{signal_id}-high-{index}",
                        "slot_return": high_return,
                        "strict_excess": 1.0,
                        "quality_hit": True,
                    },
                    {
                        "signal_id": signal_id,
                        "signal_date": when,
                        "ts_code": f"{signal_id}-base-{index}",
                        "slot_return": -2.0,
                        "strict_excess": -1.0,
                        "quality_hit": False,
                    },
                ]
            )

    cards, _, _ = analyze_filtered_events(
        pd.DataFrame(rows),
        calendar=pd.DatetimeIndex(dates),
        samples=200,
        seed=7,
        minimum_events=100,
        minimum_dates=100,
    )

    assert set(cards.signal_id) == set(SIGNAL_IDS)
    assert cards.classification.eq("event_selected").all()
    assert cards.all_event_gates.all()


def test_quality_audit_allows_unscored_events_but_rejects_out_of_range_scores() -> None:
    assert quality_percentiles_valid(pd.Series([0.0, 0.5, 1.0, None]))
    assert not quality_percentiles_valid(pd.Series([0.5, 1.01, None]))
