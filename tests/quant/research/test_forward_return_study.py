from __future__ import annotations

from datetime import date, timedelta
import inspect

import pandas as pd
import core.quant.research.forward_return_study as study_module

from core.quant.research.forward_return_study import (
    analyze_factor_panel,
    audit_event_frame,
    baseline_signal_validation_rows,
    build_feature_segment_rows,
    build_score_decile_rows,
    build_summary_rows,
    build_readme,
    build_yearly_rows,
    expand_event_views,
    factor_study_specs,
    main,
    prepare_factor_bars,
    select_cases,
    signal_prefix_difference_count,
    shared_factor_spec,
    write_study_outputs,
)


def _events(count: int = 20) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "factor_ref": ["price_volume.double_up_five.v2"] * count,
            "event_view": ["independent"] * count,
            "price_basis": ["next_open"] * count,
            "horizon": [5] * count,
            "signal_date": [
                date(2020, 12, 20) + timedelta(days=index) for index in range(count)
            ],
            "return_pct": [float(index - 10) for index in range(count)],
            "mfe_pct": [float(index) for index in range(count)],
            "mae_pct": [-float(index) / 2.0 for index in range(count)],
            "first_touch_3pct": [
                "profit_first" if index >= 10 else "loss_first"
                for index in range(count)
            ],
            "signal_score": [float(index) for index in range(count)],
            "volume_ratio_vs_prior_5": [1.0 + index * 0.1 for index in range(count)],
            "daily_return_pct": [1.0 + index * 0.2 for index in range(count)],
        }
    )


def test_factor_specs_pin_all_four_versions_and_fields() -> None:
    specs = factor_study_specs()

    assert {spec.factor_ref: spec.signal_column for spec in specs} == {
        "zg.b1.v2": "zg.b1.v2.entry_hit",
        "zg.b1.v3": "zg.b1.v3.entry_hit",
        "price_volume.double_up_five.v1": "price_volume.double_up_five.v1.hit",
        "price_volume.double_up_five.v2": "price_volume.double_up_five.v2.entry_hit",
    }
    assert all(spec.score_column.endswith(".score_0_100") for spec in specs)


def test_shared_factor_spec_uses_mainboard_universe_once() -> None:
    spec = shared_factor_spec()

    assert spec.universe == "current_mainboard_non_st"
    assert [factor.name for factor in spec.factors] == [
        "zg.b1.v2",
        "zg.b1.v3",
        "price_volume.double_up_five.v1",
        "price_volume.double_up_five.v2",
    ]


def test_summary_rows_include_full_and_out_of_sample_periods() -> None:
    rows = build_summary_rows(_events())

    assert {row["sample_period"] for row in rows} == {"full", "out_of_sample"}
    full = next(row for row in rows if row["sample_period"] == "full")
    oos = next(row for row in rows if row["sample_period"] == "out_of_sample")
    assert full["observation_count"] == 20
    assert oos["observation_count"] == 8
    assert full["factor_ref"] == "price_volume.double_up_five.v2"
    assert full["event_view"] == "independent"
    assert full["price_basis"] == "next_open"
    assert full["horizon"] == 5


def test_yearly_rows_group_on_signal_year() -> None:
    rows = build_yearly_rows(_events())

    assert {row["year"] for row in rows} == {2020, 2021}
    assert sum(row["observation_count"] for row in rows) == 20


def test_score_deciles_use_only_available_distinct_scores() -> None:
    rows = build_score_decile_rows(_events())
    full = [row for row in rows if row["sample_period"] == "full"]

    assert len(full) == 10
    assert {row["score_decile"] for row in full} == set(range(1, 11))
    assert sum(row["observation_count"] for row in full) == 20


def test_score_deciles_skip_constant_scores() -> None:
    events = _events()
    events["signal_score"] = 50.0

    assert build_score_decile_rows(events) == []


def test_feature_segments_use_predeclared_double5_features() -> None:
    rows = build_feature_segment_rows(_events())

    assert {row["feature"] for row in rows} == {
        "volume_ratio_vs_prior_5",
        "daily_return_pct",
    }
    assert all(row["factor_ref"] == "price_volume.double_up_five.v2" for row in rows)


def test_feature_segments_use_predeclared_b1_v3_features() -> None:
    events = _events(12).assign(
        factor_ref="zg.b1.v3",
        impulse_gain_pct=[12.0 + index * 2 for index in range(12)],
        up_down_volume_ratio=[1.2 + index * 0.2 for index in range(12)],
        retracement_ratio=[0.15 + index * 0.02 for index in range(12)],
        pullback_volume_ratio=[0.2 + index * 0.03 for index in range(12)],
    )

    rows = build_feature_segment_rows(events)

    assert {row["feature"] for row in rows} == {
        "impulse_gain_pct",
        "up_down_volume_ratio",
        "retracement_ratio",
        "pullback_volume_ratio",
    }


def test_prepare_factor_bars_separates_raw_and_eligible_counts() -> None:
    spec = factor_study_specs()[-1]
    bars = pd.DataFrame(
        {
            "ts_code": ["600000.SH"] * 3,
            "trade_date": [date(2024, 1, day) for day in (2, 3, 4)],
            "is_tradable": [True, True, True],
            "is_entry_eligible": [True, False, True],
        }
    )
    signals = pd.DataFrame(
        {
            "ts_code": bars["ts_code"],
            "trade_date": bars["trade_date"],
            spec.signal_column: [True, True, False],
            spec.score_column: [80.0, 70.0, 60.0],
            spec.feature_columns[0]: [1.2, 1.3, 1.4],
            spec.feature_columns[1]: [2.0, 2.5, 3.0],
        }
    )

    panel, audit = prepare_factor_bars(
        bars, signals, spec, start=date(2024, 1, 2), end=date(2024, 1, 4)
    )

    assert audit == {
        "factor_ref": spec.factor_ref,
        "raw_signal_count": 2,
        "eligible_signal_count": 1,
        "excluded_signal_count": 1,
    }
    assert panel["study_signal"].tolist() == [True, False, False]
    assert panel["volume_ratio_vs_prior_5"].tolist() == [1.2, 1.3, 1.4]


def test_prepare_factor_bars_discards_codes_without_study_signals() -> None:
    spec = factor_study_specs()[0]
    bars = pd.DataFrame(
        {
            "ts_code": ["600000.SH", "000001.SZ"],
            "trade_date": [date(2024, 1, 2)] * 2,
            "is_tradable": [True, True],
            "is_entry_eligible": [True, True],
        }
    )
    signals = pd.DataFrame(
        {
            "ts_code": bars["ts_code"],
            "trade_date": bars["trade_date"],
            spec.signal_column: [True, False],
            spec.score_column: [80.0, 20.0],
        }
    )

    panel, _ = prepare_factor_bars(
        bars, signals, spec, start=date(2024, 1, 2), end=date(2024, 1, 2)
    )

    assert panel["ts_code"].unique().tolist() == ["600000.SH"]


def test_expand_event_views_keeps_raw_and_20_day_independent_events() -> None:
    events = pd.DataFrame(
        {
            "event_id": ["a", "b", "c"],
            "ts_code": ["600000.SH"] * 3,
            "signal_date": [date(2024, 1, day) for day in (2, 3, 22)],
            "stock_trade_position": [0, 1, 20],
        }
    )

    expanded = expand_event_views(events)

    assert expanded.loc[expanded["event_view"] == "raw", "event_id"].tolist() == [
        "a",
        "b",
        "c",
    ]
    assert expanded.loc[
        expanded["event_view"] == "independent", "event_id"
    ].tolist() == ["a", "c"]


def test_event_audit_detects_date_and_cooldown_errors() -> None:
    events = pd.DataFrame(
        {
            "event_view": ["independent", "independent"],
            "price_basis": ["next_open", "next_open"],
            "ts_code": ["600000.SH", "600000.SH"],
            "signal_date": [date(2024, 1, 2), date(2024, 1, 3)],
            "entry_date": [date(2024, 1, 3), date(2024, 1, 3)],
            "target_date": [date(2024, 1, 4), date(2024, 1, 2)],
            "stock_trade_position": [0, 1],
            "horizon": [1, 1],
            "return_pct": [1.0, 0.0],
        }
    )

    audit = audit_event_frame(events)

    assert audit["date_error_count"] == 1
    assert audit["independent_cooldown_error_count"] == 1
    assert audit["zero_filled_tail_count"] == 0


def test_select_cases_is_deterministic_and_bounded() -> None:
    events = _events(40).assign(
        event_id=[f"event-{index}" for index in range(40)],
        ts_code="600000.SH",
        entry_date=lambda frame: frame["signal_date"],
        target_date=lambda frame: frame["signal_date"],
    )

    first = select_cases(events, per_group=3)
    second = select_cases(events, per_group=3)

    assert first.equals(second)
    assert len(first) <= 9
    assert {"best", "worst", "recent"}.issubset(set(first["case_type"]))


def test_write_study_outputs_creates_required_lightweight_files(tmp_path) -> None:
    cases = {
        spec.factor_ref: select_cases(
            _events(12).assign(
                factor_ref=spec.factor_ref,
                event_id=[f"{spec.factor_ref}-{index}" for index in range(12)],
                ts_code="600000.SH",
                entry_date=lambda frame: frame["signal_date"],
                target_date=lambda frame: frame["signal_date"],
            ),
            per_group=2,
        )
        for spec in factor_study_specs()
    }

    write_study_outputs(
        tmp_path,
        summary_rows=build_summary_rows(_events()),
        yearly_rows=build_yearly_rows(_events()),
        score_rows=build_score_decile_rows(_events()),
        feature_rows=build_feature_segment_rows(_events()),
        validation_rows=[{"check": "dates", "passed": True, "error_count": 0}],
        cases_by_factor=cases,
        readme="# 结论\n",
        validation="# 验证\n",
    )

    assert {
        "README.md",
        "summary.csv",
        "yearly.csv",
        "score_deciles.csv",
        "feature_segments.csv",
        "VALIDATION.md",
    }.issubset({path.name for path in tmp_path.iterdir()})
    assert all(
        (tmp_path / spec.factor_ref.replace(".", "_") / "cases.csv").exists()
        for spec in factor_study_specs()
    )


def test_analyze_factor_panel_processes_horizon_chunks(tmp_path) -> None:
    spec = factor_study_specs()[-1]
    count = 25
    panel = pd.DataFrame(
        {
            "ts_code": ["600000.SH"] * count,
            "trade_date": [date(2024, 1, 2) + timedelta(days=i) for i in range(count)],
            "continuous_open": [100.0 + i for i in range(count)],
            "continuous_high": [101.0 + i for i in range(count)],
            "continuous_low": [99.0 + i for i in range(count)],
            "continuous_close": [100.5 + i for i in range(count)],
            "is_tradable": [True] * count,
            "is_entry_eligible": [True] * count,
            "study_signal": [i in {0, 1, 20} for i in range(count)],
            spec.score_column: [50.0 + i for i in range(count)],
            "volume_ratio_vs_prior_5": [1.2] * count,
            "daily_return_pct": [2.0] * count,
        }
    )

    result = analyze_factor_panel(
        panel,
        spec,
        output=tmp_path,
        horizons=(1,),
        price_bases=("next_open",),
        persist_events=True,
    )

    raw = next(
        row
        for row in result["summary_rows"]
        if row["event_view"] == "raw" and row["sample_period"] == "full"
    )
    independent = next(
        row
        for row in result["summary_rows"]
        if row["event_view"] == "independent" and row["sample_period"] == "full"
    )
    assert raw["observation_count"] == 3
    assert independent["observation_count"] == 2
    assert result["audit"]["date_error_count"] == 0
    assert len(result["cases"]) <= 30
    assert list(tmp_path.glob("events_next_open_h1.parquet"))


def test_signal_prefix_difference_detects_only_changed_past_signals() -> None:
    spec = factor_study_specs()[0]
    full = pd.DataFrame(
        {
            "ts_code": ["600000.SH"] * 3,
            "trade_date": [date(2024, 1, day) for day in (2, 3, 4)],
            spec.signal_column: [False, True, True],
        }
    )
    same_prefix = full.iloc[:2].copy()
    changed_prefix = same_prefix.copy()
    changed_prefix.loc[1, spec.signal_column] = False

    assert (
        signal_prefix_difference_count(
            full, same_prefix, spec, start=date(2024, 1, 2), cutoff=date(2024, 1, 3)
        )
        == 0
    )
    assert (
        signal_prefix_difference_count(
            full,
            changed_prefix,
            spec,
            start=date(2024, 1, 2),
            cutoff=date(2024, 1, 3),
        )
        == 1
    )


def test_baseline_signal_validation_matches_duplicate_execution_rows(tmp_path) -> None:
    baseline = tmp_path / "comparison.csv"
    pd.DataFrame(
        {
            "buy_factor": ["zg.b1.v3", "zg.b1.v3"],
            "signal_count": [93, 93],
        }
    ).to_csv(baseline, index=False)

    rows = baseline_signal_validation_rows(
        [{"factor_ref": "zg.b1.v3", "raw_signal_count": 93}], baseline
    )

    assert rows == [
        {
            "check": "raw_signal_parity",
            "factor_ref": "zg.b1.v3",
            "expected_count": 93,
            "actual_count": 93,
            "error_count": 0,
            "passed": True,
        }
    ]


def test_readme_identifies_negative_close_and_open_as_entry_problem() -> None:
    rows = []
    for basis in ("signal_close", "next_open"):
        for horizon in (1, 2, 3, 5, 10, 20):
            rows.append(
                {
                    "factor_ref": "zg.b1.v3",
                    "event_view": "independent",
                    "price_basis": basis,
                    "horizon": horizon,
                    "sample_period": "out_of_sample",
                    "observation_count": 120,
                    "win_rate": 0.40,
                    "average_return_pct": -0.2,
                    "profit_factor": 0.9,
                }
            )

    readme = build_readme(rows, start=date(2016, 8, 29), end=date(2026, 8, 27))

    assert "zg.b1.v3" in readme
    assert "入场信号本身需要重构" in readme


def test_readme_identifies_positive_both_bases_as_gross_entry_edge() -> None:
    rows = []
    for basis in ("signal_close", "next_open"):
        for horizon in (1, 2, 3, 5, 10, 20):
            rows.append(
                {
                    "factor_ref": "price_volume.double_up_five.v1",
                    "event_view": "independent",
                    "price_basis": basis,
                    "horizon": horizon,
                    "sample_period": "out_of_sample",
                    "observation_count": 1000,
                    "win_rate": 0.48,
                    "average_return_pct": 0.2,
                    "profit_factor": 1.2,
                }
            )

    readme = build_readme(rows, start=date(2016, 8, 29), end=date(2026, 8, 27))

    assert "具备正向毛收益优势" in readme
    assert "尚不能等同于扣费后的超额收益" in readme


def test_readme_flags_exit_system_when_naked_gate_passes_but_3221_loses() -> None:
    rows = []
    for horizon in (1, 2, 3, 5, 10, 20):
        rows.append(
            {
                "factor_ref": "price_volume.double_up_five.v1",
                "event_view": "independent",
                "price_basis": "next_open",
                "horizon": horizon,
                "sample_period": "out_of_sample",
                "observation_count": 1000,
                "win_rate": 0.48,
                "average_return_pct": 0.2,
                "profit_factor": 1.2,
            }
        )

    readme = build_readme(
        rows,
        start=date(2016, 8, 29),
        end=date(2026, 8, 27),
        exit_baseline={
            "price_volume.double_up_five.v1": {
                "average_return_pct": -0.13,
                "profit_factor": 0.93,
                "average_holding_days": 5.1,
            }
        },
    )

    assert "3221" in readme
    assert "优先检查卖出体系" in readme


def test_main_parses_explicit_study_dates_and_output(monkeypatch, tmp_path) -> None:
    captured = {}

    def fake_run(**kwargs):
        captured.update(kwargs)
        return {}

    monkeypatch.setattr(
        "core.quant.research.forward_return_study.run_forward_return_study",
        fake_run,
    )

    assert (
        main(
            [
                "--start",
                "2020-01-02",
                "--end",
                "2024-12-31",
                "--output",
                str(tmp_path),
                "--no-persist-events",
            ]
        )
        == 0
    )
    assert captured["start"] == date(2020, 1, 2)
    assert captured["end"] == date(2024, 12, 31)
    assert captured["output"] == tmp_path
    assert captured["persist_events"] is False


def test_module_entrypoint_runs_after_all_runtime_helpers_are_defined() -> None:
    source = inspect.getsource(study_module)

    assert source.rfind('if __name__ == "__main__":') > source.index(
        "def write_study_outputs("
    )
