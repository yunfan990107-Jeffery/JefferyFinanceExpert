from __future__ import annotations

import pandas as pd

from core.quant.research.factor_transfer_matrix import (
    CANDIDATE_IDS,
    analyze_transfer_matrix,
    audit_transfer_outputs,
    expand_transfer_candidates,
    load_scored_events,
)


def test_expansion_creates_four_frozen_candidates_per_signal_event() -> None:
    frame = pd.DataFrame(
        {
            "signal_id": ["double5"],
            "ts_code": ["600000.SH"],
            "signal_date": pd.to_datetime(["2026-01-05"]),
            "slot_return": [1.0],
            "strict_excess": [0.5],
            "component_return_10": [0.9],
            "component_recent_volume_spike": [0.7],
            "component_gap_pct": [0.8],
            "component_body_pct": [0.1],
        }
    )

    result = expand_transfer_candidates(frame)

    assert len(result) == 4
    assert set(result.factor_id) == {
        "return_10", "recent_volume_spike", "gap_pct", "body_pct"
    }
    hits = result.set_index("factor_id").factor_hit.to_dict()
    assert hits == {
        "return_10": True,
        "recent_volume_spike": False,
        "gap_pct": True,
        "body_pct": False,
    }


def test_transfer_matrix_selects_only_pairs_that_survive_both_periods() -> None:
    dates = []
    for year in range(2016, 2027):
        dates.extend(pd.bdate_range(f"{year}-01-04", periods=10))
    strong_id = "double5__return_10"
    rows = []
    for candidate_id in CANDIDATE_IDS:
        signal_id, factor_id = candidate_id.split("__", 1)
        for index, when in enumerate(dates):
            strong = candidate_id == strong_id
            high_return = (3.0 if index % 2 == 0 else -1.0) if strong else -2.0
            high_strict = 1.0 if strong else -1.0
            rows.extend(
                [
                    {
                        "candidate_id": candidate_id,
                        "signal_id": signal_id,
                        "factor_id": factor_id,
                        "signal_date": when,
                        "ts_code": f"{candidate_id}-hit-{index}",
                        "slot_return": high_return,
                        "strict_excess": high_strict,
                        "factor_hit": True,
                    },
                    {
                        "candidate_id": candidate_id,
                        "signal_id": signal_id,
                        "factor_id": factor_id,
                        "signal_date": when,
                        "ts_code": f"{candidate_id}-base-{index}",
                        "slot_return": -2.0,
                        "strict_excess": -1.0,
                        "factor_hit": False,
                    },
                ]
            )

    cards, _, _ = analyze_transfer_matrix(
        pd.DataFrame(rows),
        calendar=pd.DatetimeIndex(dates),
        samples=200,
        seed=7,
        discovery_min_events=40,
        discovery_min_dates=40,
        confirmation_min_events=50,
        confirmation_min_dates=50,
    )

    assert len(cards) == 12
    assert cards.loc[cards.candidate_id.eq(strong_id), "classification"].iloc[0] == "transfer_selected"
    assert cards.loc[~cards.candidate_id.eq(strong_id), "classification"].ne("transfer_selected").all()


def test_load_scored_events_reuses_d7_cache_and_keeps_all_periods(tmp_path) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()
    pd.DataFrame(
        {
            "signal_id": ["double5", "b1_v2"],
            "ts_code": ["600000.SH", "600001.SH"],
            "signal_date": pd.to_datetime(["2017-01-03", "2024-01-03"]),
            "slot_return": [1.0, 2.0],
            "period": ["discovery", "confirmation"],
        }
    ).to_parquet(cache / "selected-events.parquet", index=False)
    for year, code in ((2017, "600000.SH"), (2024, "600001.SH")):
        pd.DataFrame(
            {
                "ts_code": [code],
                "trade_date": pd.to_datetime([f"{year}-01-03"]),
                "strict_excess": [0.5],
                "component_return_10": [0.9],
                "component_recent_volume_spike": [0.8],
                "component_gap_pct": [0.7],
                "component_body_pct": [0.6],
            }
        ).to_parquet(cache / f"scores-{year}.parquet", index=False)

    result = load_scored_events(cache)

    assert len(result) == 2
    assert set(result.signal_date.dt.year) == {2017, 2024}
    assert result.strict_excess.eq(0.5).all()


def test_audit_requires_all_twelve_candidates_and_unique_expansion() -> None:
    cards = pd.DataFrame({"candidate_id": CANDIDATE_IDS, "classification": "discovery_rejected"})
    events = pd.DataFrame(
        {
            "candidate_id": [CANDIDATE_IDS[0]],
            "ts_code": ["600000.SH"],
            "signal_date": pd.to_datetime(["2020-01-02"]),
            "factor_hit": [True],
        }
    )

    audit = audit_transfer_outputs(cards, events)

    assert audit["passed"] is True
    assert audit["candidate_count"] == 12
    assert audit["selected_candidates"] == []
