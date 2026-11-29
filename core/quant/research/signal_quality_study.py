"""Run the D3 walk-forward signal-quality study on independent Double-Up-Five events."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import inspect
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from core.quant.data.repository import QuantRepository
from core.quant.research.calendar_statistics import calendar_bootstrap, holm_adjust
from core.quant.research.context_factor_study import load_d0_inputs
from core.quant.research.signal_quality_catalog import CANDIDATE_IDS, FEATURES
from core.quant.research.signal_quality_features import load_signal_features, write_year_cache
from core.quant.research.signal_quality_model import fit_ridge
from core.quant.research.signal_quality_statistics import (
    assign_frozen_tail,
    expanding_year_folds,
    score_low_heat,
    summarize_signal_group,
)

STUDY_VERSION = "signal-quality.d3.v1"
FEATURE_IDS = tuple(item.feature_id for item in FEATURES)


@dataclass(frozen=True)
class StudyConfig:
    database: Path
    d0_manifest: Path
    output: Path
    cache_dir: Path
    bootstrap_samples: int = 1000
    seed: int = 7


def _outcomes(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.copy()
    closed = result.status.eq("closed")
    entered = result.entered.eq(True)
    result["complete"] = pd.to_numeric(result.net_return_pct, errors="coerce").where(closed)
    result["stress"] = np.select(
        [closed, entered & ~closed],
        [pd.to_numeric(result.net_return_pct, errors="coerce"), -100.0],
        default=0.0,
    )
    return result


def _high_vs_rest_daily(frame: pd.DataFrame, outcome: str) -> pd.Series:
    selected = frame.loc[frame.score_group.notna(), ["signal_date", "score_group", outcome]].copy()
    selected[outcome] = pd.to_numeric(selected[outcome], errors="coerce")
    selected["side"] = np.where(selected.score_group.eq("high"), "high", "rest")
    daily = selected.groupby(["signal_date", "side"], observed=True)[outcome].mean().unstack()
    if not {"high", "rest"}.issubset(daily.columns):
        return pd.Series(dtype=float, name="high_minus_rest")
    result = (daily.high - daily.rest).dropna()
    result.name = "high_minus_rest"
    return result


def _build_predictions(frame: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    work = _outcomes(frame)
    work["signal_date"] = pd.to_datetime(work.signal_date)
    work["exit_date"] = pd.to_datetime(work.exit_date, errors="coerce")
    work["low_heat_score"] = score_low_heat(work)
    work["date_residual"] = work.complete - work.groupby("signal_date").complete.transform("mean")
    rows, model_rows = [], []
    carry = [
        "signal_date", "ts_code", "period", "status", "entered", "complete", "stress",
        *[name for name in ("industry", "liquidity", "volatility", "total_mv") if name in work],
    ]
    for fold in expanding_year_folds(work, first_test_year=2021):
        train = work.loc[fold.train_index]
        test = work.loc[fold.test_index]
        train_end = pd.to_datetime(train.signal_date).max()
        test_start = pd.Timestamp(f"{fold.test_year}-01-01")
        model_train = train.loc[train.exit_date.lt(test_start)]
        if model_train.complete.notna().sum() < 2:
            raise ValueError(f"insufficient purged training labels for {fold.test_year}")
        train_label_end = model_train.exit_date.max()

        low_heat = test.loc[:, carry].copy()
        low_heat["candidate_id"] = CANDIDATE_IDS[0]
        low_heat["candidate_score"] = test.low_heat_score.to_numpy()
        low_heat["score_group"] = assign_frozen_tail(
            test.low_heat_score, train.low_heat_score
        ).to_numpy()
        low_heat["test_year"] = fold.test_year
        low_heat["train_end"] = train_end
        low_heat["train_label_end"] = train_label_end
        rows.append(low_heat)

        model = fit_ridge(model_train, FEATURE_IDS, target="date_residual", alpha=10.0)
        for feature_id, coefficient in zip(model.feature_ids, model.coefficients):
            model_rows.append({
                "candidate_id": CANDIDATE_IDS[1], "test_year": fold.test_year,
                "feature_id": feature_id, "coefficient": float(coefficient),
                "intercept": model.intercept, "alpha": model.alpha,
                "training_observations": int(model_train.complete.notna().sum()),
                "train_label_end": train_label_end,
            })
        training_prediction = pd.Series(model.predict(train), index=train.index)
        test_prediction = pd.Series(model.predict(test), index=test.index)
        ridge = test.loc[:, carry].copy()
        ridge["candidate_id"] = CANDIDATE_IDS[1]
        ridge["candidate_score"] = test_prediction.to_numpy()
        ridge["score_group"] = assign_frozen_tail(
            test_prediction, training_prediction
        ).to_numpy()
        ridge["test_year"] = fold.test_year
        ridge["train_end"] = train_end
        ridge["train_label_end"] = train_label_end
        rows.append(ridge)
    if not rows:
        raise ValueError("no walk-forward test years are available")
    return pd.concat(rows, ignore_index=True), pd.DataFrame(model_rows)


def _date_tercile(frame: pd.DataFrame, column: str) -> pd.Series:
    numeric = pd.to_numeric(frame[column], errors="coerce")
    ranks = numeric.groupby([frame.candidate_id, pd.to_datetime(frame.signal_date)]).rank(
        pct=True, method="average"
    )
    result = np.ceil(ranks * 3).clip(1, 3)
    return pd.Series(result, index=frame.index, dtype="Int64")


def matched_high_deltas(predictions: pd.DataFrame) -> pd.DataFrame:
    required = {
        "candidate_id", "test_year", "signal_date", "ts_code", "score_group",
        "industry", "total_mv", "liquidity", "complete", "stress",
    }
    if not required.issubset(predictions.columns):
        raise ValueError(f"missing matching columns: {sorted(required - set(predictions.columns))}")
    frame = predictions.copy()
    frame["size_tercile"] = _date_tercile(frame, "total_mv")
    frame["liquidity_tercile"] = _date_tercile(frame, "liquidity")
    keys = [
        "candidate_id", "test_year", "signal_date", "industry",
        "size_tercile", "liquidity_tercile",
    ]
    valid = frame.dropna(subset=["industry", "size_tercile", "liquidity_tercile"])
    high = valid.loc[valid.score_group.eq("high")]
    controls = valid.loc[~valid.score_group.eq("high")]
    rows = []
    for outcome in ("complete", "stress"):
        aggregate = controls.groupby(keys, observed=True)[outcome].agg(
            matched_control_mean="mean", matched_control_count="count"
        ).reset_index()
        matched = high[keys + ["ts_code", outcome]].merge(
            aggregate, on=keys, how="inner", validate="many_to_one"
        )
        matched["outcome"] = outcome
        matched["signal_value"] = pd.to_numeric(matched[outcome], errors="coerce")
        matched["matched_delta"] = matched.signal_value - matched.matched_control_mean
        rows.append(matched.drop(columns=[outcome]))
    return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()


def random_same_day_baseline(
    predictions: pd.DataFrame,
    *,
    repetitions: int = 100,
    seed: int = 7,
    outcome: str = "complete",
) -> pd.DataFrame:
    if repetitions < 1:
        raise ValueError("repetitions must be positive")
    required = {"candidate_id", "signal_date", "score_group", outcome}
    if not required.issubset(predictions.columns):
        raise ValueError(f"missing random-baseline columns: {sorted(required - set(predictions.columns))}")
    rng = np.random.default_rng(seed)
    rows = []
    for candidate, candidate_frame in predictions.groupby("candidate_id"):
        daily_groups = list(candidate_frame.groupby("signal_date", sort=True))
        for repetition in range(repetitions):
            effects = []
            for _, day in daily_groups:
                values = pd.to_numeric(day[outcome], errors="coerce").dropna().to_numpy()
                high = pd.to_numeric(
                    day.loc[day.score_group.eq("high"), outcome], errors="coerce"
                ).dropna().to_numpy()
                if not len(values) or not len(high):
                    continue
                count = min(len(high), len(values))
                random_mean = values[rng.choice(len(values), size=count, replace=False)].mean()
                effects.append(float(high.mean() - random_mean))
            rows.append({
                "candidate_id": candidate, "repetition": repetition,
                "outcome": outcome, "effect": float(np.mean(effects)) if effects else np.nan,
                "observed_dates": len(effects), "seed": seed,
            })
    return pd.DataFrame(rows)


def _matched_summaries(matched: pd.DataFrame, calendar, samples: int, seed: int):
    metric_rows, comparison_rows = [], []
    for (candidate, outcome), frame in matched.groupby(["candidate_id", "outcome"]):
        for year, yearly_frame in frame.groupby("test_year"):
            values = pd.to_numeric(yearly_frame.matched_delta, errors="coerce").dropna()
            metric_rows.append({
                "candidate_id": candidate, "outcome": outcome, "test_year": int(year),
                "observations": int(len(values)), "dates": int(yearly_frame.signal_date.nunique()),
                "average_delta": float(values.mean()) if len(values) else np.nan,
                "mean_control_count": float(yearly_frame.matched_control_count.mean()),
            })
        daily = frame.groupby("signal_date").matched_delta.mean().dropna()
        result = calendar_bootstrap(daily, calendar, samples=samples, seed=seed, block_length=20)
        comparison_rows.append({"candidate_id": candidate, "outcome": outcome, **result})
    return pd.DataFrame(metric_rows), pd.DataFrame(comparison_rows)


def _group_metrics(predictions: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for (candidate, year), frame in predictions.groupby(["candidate_id", "test_year"]):
        for label in ("all", "high", "middle", "low", "rest"):
            selected = frame if label == "all" else (
                frame.loc[~frame.score_group.eq("high")] if label == "rest"
                else frame.loc[frame.score_group.eq(label)]
            )
            for outcome in ("complete", "stress"):
                rows.append({
                    "candidate_id": candidate, "test_year": int(year),
                    "group": label, "outcome": outcome,
                    **summarize_signal_group(selected, outcome),
                })
    for candidate, frame in predictions.groupby("candidate_id"):
        for label in ("all", "high", "middle", "low", "rest"):
            selected = frame if label == "all" else (
                frame.loc[~frame.score_group.eq("high")] if label == "rest"
                else frame.loc[frame.score_group.eq(label)]
            )
            for outcome in ("complete", "stress"):
                rows.append({
                    "candidate_id": candidate, "test_year": "all",
                    "group": label, "outcome": outcome,
                    **summarize_signal_group(selected, outcome),
                })
    return pd.DataFrame(rows)


def _comparisons(predictions: pd.DataFrame, calendar, samples: int, seed: int):
    comparison_rows, yearly_rows, daily_rows = [], [], []
    dates = pd.DatetimeIndex(calendar)
    for candidate, frame in predictions.groupby("candidate_id"):
        for outcome in ("complete", "stress"):
            daily = _high_vs_rest_daily(frame, outcome)
            for when, effect in daily.items():
                daily_rows.append({
                    "candidate_id": candidate, "outcome": outcome,
                    "signal_date": when, "effect": effect,
                })
            yearly = daily.groupby(daily.index.year).mean()
            for year, estimate in yearly.items():
                yearly_rows.append({
                    "candidate_id": candidate, "outcome": outcome,
                    "year": int(year), "estimate": float(estimate),
                })
            for block_length in (20, 40):
                result = calendar_bootstrap(
                    daily, dates, samples=samples, seed=seed, block_length=block_length
                )
                comparison_rows.append({
                    "candidate_id": candidate, "outcome": outcome,
                    "positive_years": int(yearly.gt(0).sum()),
                    "total_years": int(len(yearly)), **result,
                })
    comparisons = pd.DataFrame(comparison_rows)
    primary = comparisons.outcome.eq("complete") & comparisons.requested_block_length.eq(20)
    comparisons["p_holm"] = np.nan
    comparisons.loc[primary, "p_holm"] = holm_adjust(
        comparisons.loc[primary, "p_centered"].tolist()
    )
    return comparisons, pd.DataFrame(yearly_rows), pd.DataFrame(daily_rows)


def _candidate_cards(
    comparisons: pd.DataFrame,
    yearly: pd.DataFrame,
    metrics: pd.DataFrame,
) -> pd.DataFrame:
    cards = []
    for candidate in CANDIDATE_IDS:
        primary = comparisons.loc[
            comparisons.candidate_id.eq(candidate)
            & comparisons.outcome.eq("complete")
            & comparisons.requested_block_length.eq(20)
        ].iloc[0]
        years = yearly.loc[
            yearly.candidate_id.eq(candidate) & yearly.outcome.eq("complete"), "estimate"
        ]
        drop_best = float((years.sum() - years.max()) / (len(years) - 1)) if len(years) > 1 else np.nan
        aggregate = metrics.loc[
            metrics.candidate_id.eq(candidate)
            & metrics.test_year.astype(str).eq("all")
            & metrics.outcome.eq("complete")
        ].set_index("group")
        win_delta = float(aggregate.loc["high", "win_rate"] - aggregate.loc["rest", "win_rate"])
        q05_delta = float(aggregate.loc["high", "q05"] - aggregate.loc["rest", "q05"])
        tail_gate = win_delta >= .03 or q05_delta >= .20 * abs(float(aggregate.loc["rest", "q05"]))
        gates = {
            "effect_gate": pd.notna(primary.estimate) and float(primary.estimate) >= .50,
            "interval_gate": pd.notna(primary.lower) and float(primary.lower) > 0,
            "holm_gate": pd.notna(primary.p_holm) and float(primary.p_holm) < .05,
            "year_gate": int(primary.positive_years) >= 4 and int(primary.total_years) >= 6,
            "drop_best_gate": np.isfinite(drop_best) and drop_best > 0,
            "tail_or_win_gate": tail_gate,
        }
        passed = all(gates.values())
        cards.append({
            "candidate_id": candidate,
            "classification": "event_selected" if passed else (
                "watch" if pd.notna(primary.estimate) and float(primary.estimate) > 0 else "rejected"
            ),
            "effect_pct_points": primary.estimate,
            "lower": primary.lower, "upper": primary.upper,
            "p_holm": primary.p_holm,
            "positive_years": primary.positive_years,
            "total_years": primary.total_years,
            "drop_best_effect": drop_best,
            "win_rate_delta": win_delta,
            "q05_delta": q05_delta,
            **gates,
        })
    return pd.DataFrame(cards)


def validate_outputs(outputs: dict) -> dict[str, object]:
    predictions = outputs["predictions"]
    cards = outputs["cards"]
    comparisons = outputs["comparisons"]
    duplicate_count = int(predictions[
        ["candidate_id", "signal_date", "ts_code"]
    ].duplicated().sum())
    years_by_candidate = {
        candidate: set(group.test_year.astype(int))
        for candidate, group in predictions.groupby("candidate_id")
    }
    expected_years = set(predictions.test_year.astype(int))
    same_years = all(years == expected_years for years in years_by_candidate.values())
    train_leak = int((pd.to_datetime(predictions.train_end).dt.year >= predictions.test_year).sum())
    label_leak = int((pd.to_datetime(predictions.train_label_end).dt.year >= predictions.test_year).sum())
    primary = comparisons.loc[
        comparisons.outcome.eq("complete") & comparisons.requested_block_length.eq(20)
    ]
    passed = (
        set(predictions.candidate_id) == set(CANDIDATE_IDS)
        and set(cards.candidate_id) == set(CANDIDATE_IDS)
        and duplicate_count == 0 and same_years and train_leak == 0 and label_leak == 0
        and len(primary) == len(CANDIDATE_IDS)
        and pd.to_numeric(primary.observed_dates, errors="coerce").fillna(0).gt(0).all()
    )
    return {
        "passed": bool(passed), "prediction_rows": int(len(predictions)),
        "duplicate_predictions": duplicate_count,
        "training_year_leaks": train_leak,
        "training_label_year_leaks": label_leak,
        "test_years": sorted(expected_years),
        "candidates_with_complete_years": int(sum(years == expected_years for years in years_by_candidate.values())),
    }


def run_analysis(
    frame: pd.DataFrame,
    *,
    calendar,
    output: Path,
    samples: int = 1000,
    seed: int = 7,
) -> dict:
    required = {
        "signal_date", "exit_date", "ts_code", "period", "status", "entered", "net_return_pct",
        *FEATURE_IDS,
    }
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"missing analysis columns: {sorted(missing)}")
    predictions, model_coefficients = _build_predictions(frame)
    metrics = _group_metrics(predictions)
    comparisons, yearly, daily = _comparisons(predictions, calendar, samples, seed)
    cards = _candidate_cards(comparisons, yearly, metrics)
    matched = matched_high_deltas(predictions)
    matched_metrics, matched_comparisons = _matched_summaries(
        matched, calendar, samples, seed
    )
    random_baseline = random_same_day_baseline(predictions, repetitions=100, seed=seed)
    feature_coverage = pd.DataFrame([
        {
            "feature_id": feature_id,
            "finite_observations": int(pd.to_numeric(frame[feature_id], errors="coerce").replace(
                [np.inf, -np.inf], np.nan
            ).notna().sum()),
            "coverage_ratio": float(pd.to_numeric(frame[feature_id], errors="coerce").replace(
                [np.inf, -np.inf], np.nan
            ).notna().mean()),
        }
        for feature_id in FEATURE_IDS
    ])
    outputs = {
        "predictions": predictions, "group_metrics": metrics,
        "comparisons": comparisons, "yearly": yearly,
        "paired_daily": daily, "cards": cards,
        "model_coefficients": model_coefficients,
        "feature_coverage": feature_coverage,
        "matched_metrics": matched_metrics,
        "matched_comparisons": matched_comparisons,
        "random_baseline": random_baseline,
    }
    audit = validate_outputs(outputs)
    outputs["audit"] = audit
    target = Path(output)
    target.mkdir(parents=True, exist_ok=True)
    persisted = set(outputs).difference({"predictions"})
    for name, value in outputs.items():
        if name in persisted and isinstance(value, pd.DataFrame):
            value.to_csv(target / f"{name}.csv", index=False)
    (target / "audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if not audit["passed"]:
        raise AssertionError("D3 output audit failed")
    return outputs


def _signature(paths: list[Path], payload: dict) -> str:
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode())
    for path in paths:
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _load_or_build_panel(config: StudyConfig, d0: dict, label_paths: list[Path]) -> tuple[pd.DataFrame, Path]:
    code_paths = [
        Path(__file__).with_name("signal_quality_catalog.py"),
        Path(__file__).with_name("signal_quality_features.py"),
    ]
    signature = _signature(code_paths, {
        "version": STUDY_VERSION, "d0": d0["signature"],
        "panel_contract": "signals-plus-exit-date.v2",
    })
    cache = config.cache_dir / signature[:20]
    paths = [cache / f"features-{year}.parquet" for year in range(2016, 2027)]
    if all(path.exists() for path in paths):
        return pd.concat([pd.read_parquet(path) for path in paths], ignore_index=True), cache
    cache.mkdir(parents=True, exist_ok=True)
    connection = duckdb.connect()
    database = str(config.database.resolve()).replace("\\", "/").replace("'", "''")
    connection.execute(f"ATTACH '{database}' AS q (READ_ONLY)")
    connection.read_parquet([str(path) for path in label_paths]).create_view("events")
    connection.execute("""
        CREATE TEMP VIEW signals AS
        SELECT DISTINCT ts_code, signal_date
        FROM events WHERE B AND period <> 'purged'
    """)
    features = load_signal_features(connection, "signals", "q")
    labels = connection.execute("""
        SELECT e.signal_date, e.exit_date, e.ts_code, e.period, e.status, e.entered,
               e.net_return_pct, e.industry, e.liquidity, e.volatility,
               b.total_mv
        FROM events e
        LEFT JOIN q.raw_daily_basic b
          ON e.ts_code=b.ts_code AND CAST(e.signal_date AS DATE)=b.trade_date
        WHERE e.B AND e.period <> 'purged'
    """).df()
    connection.close()
    labels["signal_date"] = pd.to_datetime(labels.signal_date)
    panel = labels.merge(features, on=["ts_code", "signal_date"], how="left", validate="one_to_one")
    for year, path in zip(range(2016, 2027), paths):
        write_year_cache(panel, year, path)
        print(json.dumps({"stage": "features", "year": year}, ensure_ascii=False), flush=True)
    return panel, cache


def run_study(config: StudyConfig) -> dict:
    d0, label_paths = load_d0_inputs(config.d0_manifest)
    panel, cache = _load_or_build_panel(config, d0, label_paths)
    repo = QuantRepository(config.database, read_only=True)
    try:
        calendar = pd.DatetimeIndex(repo.load_trade_dates(
            pd.Timestamp("2021-01-01").date(), pd.Timestamp("2026-08-27").date()
        ))
    finally:
        repo.close()
    config.output.mkdir(parents=True, exist_ok=True)
    manifest_path = config.output / "manifest.json"
    manifest = {
        "version": STUDY_VERSION, "status": "running",
        "config": {key: str(value) if isinstance(value, Path) else value for key, value in asdict(config).items()},
        "d0_signature": d0["signature"], "feature_cache": str(cache.resolve()),
        "candidate_ids": list(CANDIDATE_IDS), "feature_ids": list(FEATURE_IDS),
        "evidence_status": "retrospective; all historical periods have been examined",
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    outputs = run_analysis(
        panel, calendar=calendar, output=config.output,
        samples=config.bootstrap_samples, seed=config.seed,
    )
    manifest.update(
        status="complete",
        report_signature=_signature(
            [Path(__file__), Path(__file__).with_name("signal_quality_statistics.py"),
             Path(__file__).with_name("signal_quality_model.py")],
            {"d0": d0["signature"]},
        ),
        audit=outputs["audit"],
    )
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"stage": "complete", "output": str(config.output.resolve())}, ensure_ascii=False), flush=True)
    return outputs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--d0-manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cache-dir", required=True, type=Path)
    parser.add_argument("--bootstrap-samples", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=7)
    values = parser.parse_args()
    run_study(StudyConfig(
        values.db, values.d0_manifest, values.output, values.cache_dir,
        values.bootstrap_samples, values.seed,
    ))


if __name__ == "__main__":
    main()
