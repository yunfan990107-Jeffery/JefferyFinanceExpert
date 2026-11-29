import pandas as pd
import duckdb

from core.quant.research.base_signal_attribution import (
    build_year_panel,
    load_raw_signal_events,
    run_analysis,
    select_nonoverlapping,
)


def test_nonoverlap_rejected_orders_do_not_block_and_positions_do():
    frame = pd.DataFrame({
        "signal_id": ["b1"] * 5,
        "ts_code": ["a", "a", "a", "a", "b"],
        "signal_date": pd.to_datetime([
            "2022-01-03", "2022-01-04", "2022-01-05", "2022-01-21", "2022-01-04",
        ]),
        "entered": [False, True, True, True, True],
        "exit_date": pd.to_datetime([
            None, "2022-01-20", "2022-01-18", "2022-02-01", "2022-01-10",
        ]),
    })
    result = select_nonoverlapping(frame)
    selected = result.loc[result.selected, ["ts_code", "signal_date"]]
    assert list(selected.itertuples(index=False, name=None)) == [
        ("a", pd.Timestamp("2022-01-03")),
        ("a", pd.Timestamp("2022-01-04")),
        ("a", pd.Timestamp("2022-01-21")),
        ("b", pd.Timestamp("2022-01-04")),
    ]


def test_nonoverlap_is_independent_between_signal_types():
    frame = pd.DataFrame({
        "signal_id": ["b1", "brick"],
        "ts_code": ["a", "a"],
        "signal_date": pd.to_datetime(["2022-01-03", "2022-01-04"]),
        "entered": [True, True],
        "exit_date": pd.to_datetime(["2022-01-20", "2022-01-20"]),
    })
    assert select_nonoverlapping(frame).selected.all()


def test_signal_join_and_year_panel_use_non_signal_matched_controls(tmp_path):
    date = pd.Timestamp("2022-01-04")
    codes = ["target", "same", "other_signal", "industry", "size", "liq", "same2"]
    labels = pd.DataFrame({
        "signal_date": [date] * 7,
        "exit_date": [date + pd.Timedelta(days=30)] * 7,
        "ts_code": codes,
        "period": ["test"] * 7,
        "status": ["closed"] * 7,
        "entered": [True] * 7,
        "net_return_pct": [5.0, 1.0, 99.0, 99.0, 99.0, 99.0, 3.0],
        "industry": ["I1", "I1", "I1", "I2", "I1", "I1", "I1"],
        "liquidity": [2, 2, 2, 2, 2, 100, 2],
    })
    label_path = tmp_path / "labels.parquet"
    labels.to_parquet(label_path, index=False)
    b1_path = tmp_path / "b1.parquet"
    pd.DataFrame({
        "ts_code": codes,
        "trade_date": [date] * 7,
        "entry_hit": [True, False, True, False, False, False, False],
    }).to_parquet(b1_path, index=False)
    brick_path = tmp_path / "brick.parquet"
    pd.DataFrame({
        "ts_code": codes,
        "trade_date": [date] * 7,
        "strong_entry_signal": [False, False, False, True, False, False, False],
    }).to_parquet(brick_path, index=False)
    connection = duckdb.connect()
    connection.execute("CREATE SCHEMA q")
    connection.execute("CREATE TABLE q.raw_daily_basic(ts_code VARCHAR, trade_date DATE, total_mv DOUBLE)")
    connection.executemany(
        "INSERT INTO q.raw_daily_basic VALUES (?, ?, ?)",
        [(code, date.date(), value) for code, value in zip(codes, [2, 2, 2, 2, 100, 2, 2])],
    )
    raw = load_raw_signal_events(
        connection, label_path=label_path, b1_path=b1_path, brick_path=brick_path
    )
    assert len(raw) == 3
    selected = select_nonoverlapping(raw)
    selected = selected.loc[selected.selected & selected.ts_code.eq("target")]
    result = build_year_panel(
        connection,
        label_path=label_path,
        b1_path=b1_path,
        brick_path=brick_path,
        selected=selected,
        year=2022,
    )
    connection.close()
    assert len(result) == 1
    assert result.signal_id.iloc[0] == "b1_v2"
    assert result.matched_control_count.iloc[0] == 2
    assert result.matched_control_mean.iloc[0] == 2.0
    assert result.matched_excess.iloc[0] == 3.0


def test_run_analysis_emits_two_candidates_and_audited_outputs(tmp_path):
    rows = []
    for year in range(2021, 2027):
        for day in range(8):
            for signal_id, effect in (("b1_v2", 1.0), ("brick_strong", -0.5)):
                rows.append({
                    "signal_id": signal_id,
                    "ts_code": f"{signal_id}-{day}",
                    "signal_date": pd.Timestamp(year, 1, 3) + pd.Timedelta(days=day),
                    "period": "test",
                    "status": "closed",
                    "entered": True,
                    "complete": 2.0 + effect,
                    "stress": 2.0 + effect,
                    "matched_excess": effect,
                    "matched_stress_excess": effect,
                    "matched_control_count": 3,
                })
    panel = pd.DataFrame(rows)
    result = run_analysis(
        panel,
        calendar=pd.date_range("2021-01-01", "2026-12-31", freq="B"),
        output=tmp_path,
        samples=50,
        seed=7,
    )
    assert set(result["cards"].signal_id) == {"b1_v2", "brick_strong"}
    assert result["audit"]["passed"]
    assert (tmp_path / "cards.csv").exists()
    assert (tmp_path / "audit.json").exists()
