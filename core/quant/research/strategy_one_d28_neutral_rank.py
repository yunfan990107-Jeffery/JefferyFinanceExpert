"""D28 pre-portfolio test of a style-neutral walk-forward ranker.

This study answers one narrow question left open by D3: does the fixed
20-feature ridge model retain signal-selection value after its *training
target* is neutralised by signal date, historical industry, size and
liquidity?  It does not alter Strategy One unless the matched event gate
passes; portfolio replay is deliberately a later stage.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository
from core.quant.research.signal_quality_catalog import FEATURES
from core.quant.research.signal_quality_model import fit_ridge
from core.quant.research.signal_quality_statistics import (
    assign_frozen_tail,
    expanding_year_folds,
)
from core.quant.research.signal_quality_study import (
    _comparisons,
    _group_metrics,
    _matched_summaries,
    _outcomes,
    matched_high_deltas,
)


CANDIDATE_ID = "style_neutral_ridge_v1"
FEATURE_IDS = tuple(feature.feature_id for feature in FEATURES)
STUDY_VERSION = "strategy-one-optimization.d28.v1"


def _date_tercile(frame: pd.DataFrame, column: str) -> pd.Series:
    numeric = pd.to_numeric(frame[column], errors="coerce")
    dates = pd.to_datetime(frame.signal_date, errors="coerce")
    ranks = numeric.groupby(dates).rank(pct=True, method="average")
    return pd.Series(np.ceil(ranks * 3).clip(1, 3), index=frame.index, dtype="Int64")


def style_neutral_target(
    frame: pd.DataFrame,
    *,
    target: str,
    minimum_group: int = 3,
) -> pd.Series:
    """Remove same-day industry, size and liquidity group mean from a label.

    Sparse style groups fall back to the same-day mean.  Only labels from the
    supplied frame are used, so callers must pass a purged historical training
    slice when fitting a model.
    """
    required = {"signal_date", "industry", "total_mv", "liquidity", target}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"missing neutral-target columns: {sorted(missing)}")
    if minimum_group < 2:
        raise ValueError("minimum_group must be at least two")

    work = frame.loc[:, list(required)].copy()
    work["signal_date"] = pd.to_datetime(work.signal_date, errors="coerce")
    work["industry"] = work.industry.fillna("UNKNOWN").astype(str)
    work[target] = pd.to_numeric(work[target], errors="coerce")
    work["size_tercile"] = _date_tercile(work, "total_mv")
    work["liquidity_tercile"] = _date_tercile(work, "liquidity")
    keys = ["signal_date", "industry", "size_tercile", "liquidity_tercile"]
    grouped = work.groupby(keys, observed=True, dropna=False)[target]
    group_mean = grouped.transform("mean")
    group_count = grouped.transform("count")
    day_mean = work.groupby("signal_date", dropna=False)[target].transform("mean")
    reference = group_mean.where(group_count.ge(minimum_group), day_mean)
    result = work[target] - reference
    result.name = "style_neutral_target"
    return result


def prepare_model_training(
    train: pd.DataFrame,
    *,
    test_start: pd.Timestamp,
) -> pd.DataFrame:
    """Purge unavailable outcomes before constructing the neutral target."""
    normalized = train.copy()
    normalized["exit_date"] = pd.to_datetime(normalized.exit_date, errors="coerce")
    normalized["complete"] = pd.to_numeric(normalized.complete, errors="coerce")
    model_train = normalized.loc[
        normalized.exit_date.lt(test_start) & normalized.complete.notna()
    ].copy()
    model_train["neutral_complete"] = style_neutral_target(
        model_train,
        target="complete",
        minimum_group=3,
    )
    return model_train


def build_neutral_predictions(
    frame: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Fit on purged prior years and score each following year exactly once."""
    required = {
        "signal_date", "exit_date", "ts_code", "period", "status", "entered",
        "net_return_pct", "industry", "liquidity", "volatility", "total_mv",
        *FEATURE_IDS,
    }
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"missing D28 panel columns: {sorted(missing)}")

    work = _outcomes(frame)
    work["signal_date"] = pd.to_datetime(work.signal_date)
    work["exit_date"] = pd.to_datetime(work.exit_date, errors="coerce")
    carry = [
        "signal_date", "ts_code", "period", "status", "entered", "complete",
        "stress", "industry", "liquidity", "volatility", "total_mv",
    ]
    predictions: list[pd.DataFrame] = []
    coefficient_rows: list[dict[str, Any]] = []
    for fold in expanding_year_folds(work, first_test_year=2021):
        train = work.loc[fold.train_index]
        test = work.loc[fold.test_index]
        test_start = pd.Timestamp(f"{fold.test_year}-01-01")
        model_train = prepare_model_training(train, test_start=test_start)
        if len(model_train) < 100:
            raise ValueError(f"insufficient purged D28 labels for {fold.test_year}")
        model = fit_ridge(
            model_train,
            FEATURE_IDS,
            target="neutral_complete",
            alpha=10.0,
        )
        training_prediction = pd.Series(model.predict(train), index=train.index)
        test_prediction = pd.Series(model.predict(test), index=test.index)
        scored = test.loc[:, carry].copy()
        scored["candidate_id"] = CANDIDATE_ID
        scored["candidate_score"] = test_prediction.to_numpy()
        scored["score_group"] = assign_frozen_tail(
            test_prediction,
            training_prediction,
        ).to_numpy()
        scored["test_year"] = fold.test_year
        scored["train_end"] = train.signal_date.max()
        scored["train_label_end"] = model_train.exit_date.max()
        predictions.append(scored)
        coefficient_rows.extend({
            "candidate_id": CANDIDATE_ID,
            "test_year": fold.test_year,
            "feature_id": feature_id,
            "coefficient": float(coefficient),
            "intercept": model.intercept,
            "alpha": model.alpha,
            "training_observations": int(len(model_train)),
            "train_label_end": model_train.exit_date.max(),
        } for feature_id, coefficient in zip(model.feature_ids, model.coefficients))
    if not predictions:
        raise ValueError("no D28 walk-forward test years are available")
    return pd.concat(predictions, ignore_index=True), pd.DataFrame(coefficient_rows)


def evaluate_event_gate(
    predictions: pd.DataFrame,
    group_metrics: pd.DataFrame,
    matched_metrics: pd.DataFrame,
    matched_comparisons: pd.DataFrame,
) -> dict[str, Any]:
    """Apply the pre-registered event gate before any portfolio replay."""
    complete = matched_comparisons.loc[
        matched_comparisons.candidate_id.eq(CANDIDATE_ID)
        & matched_comparisons.outcome.eq("complete")
    ].iloc[0]
    stress = matched_comparisons.loc[
        matched_comparisons.candidate_id.eq(CANDIDATE_ID)
        & matched_comparisons.outcome.eq("stress")
    ].iloc[0]
    yearly = matched_metrics.loc[
        matched_metrics.candidate_id.eq(CANDIDATE_ID)
        & matched_metrics.outcome.eq("complete")
    ]
    aggregate = group_metrics.loc[
        group_metrics.candidate_id.eq(CANDIDATE_ID)
        & group_metrics.test_year.astype(str).eq("all")
        & group_metrics.outcome.eq("complete")
    ].set_index("group")
    raw_average_delta = float(
        aggregate.loc["high", "average"] - aggregate.loc["rest", "average"]
    )
    gates = {
        "matched_effect_ge_0_20pp": float(complete.estimate) >= 0.20,
        "matched_lower_gt_zero": float(complete.lower) > 0.0,
        "matched_stress_nonnegative": float(stress.estimate) >= 0.0,
        "positive_years_ge_4_of_6": (
            int(yearly.average_delta.gt(0).sum()) >= 4 and len(yearly) >= 6
        ),
        "matched_dates_ge_100": int(complete.observed_dates) >= 100,
        "raw_high_minus_rest_positive": raw_average_delta > 0.0,
    }
    return {
        "candidate_id": CANDIDATE_ID,
        "passed": bool(all(gates.values())),
        "gates": gates,
        "matched_complete_effect_pct_points": float(complete.estimate),
        "matched_complete_lower": float(complete.lower),
        "matched_complete_upper": float(complete.upper),
        "matched_stress_effect_pct_points": float(stress.estimate),
        "positive_years": int(yearly.average_delta.gt(0).sum()),
        "total_years": int(len(yearly)),
        "matched_dates": int(complete.observed_dates),
        "raw_average_delta_pct_points": raw_average_delta,
        "prediction_rows": int(len(predictions)),
    }


def run_study(
    *,
    panel_dir: Path,
    output: Path,
    settings: QuantSettings | None = None,
    samples: int = 1000,
    seed: int = 7,
) -> dict[str, Any]:
    settings = settings or QuantSettings.from_env()
    paths = sorted(panel_dir.glob("features-*.parquet"))
    if not paths:
        raise ValueError("D28 input panel cache is empty")
    panel = pd.concat([pd.read_parquet(path) for path in paths], ignore_index=True)
    predictions, coefficients = build_neutral_predictions(panel)
    repository = QuantRepository(settings.db_path, read_only=True)
    try:
        start = pd.to_datetime(predictions.signal_date).min().date()
        end = pd.to_datetime(predictions.signal_date).max().date()
        calendar = pd.DatetimeIndex(repository.load_trade_dates(start, end))
        data_version = repository.data_version()
    finally:
        repository.close()

    group_metrics = _group_metrics(predictions)
    comparisons, yearly, _ = _comparisons(predictions, calendar, samples, seed)
    matched = matched_high_deltas(predictions)
    matched_metrics, matched_comparisons = _matched_summaries(
        matched,
        calendar,
        samples,
        seed,
    )
    decision = evaluate_event_gate(
        predictions,
        group_metrics,
        matched_metrics,
        matched_comparisons,
    )
    train_leaks = int(
        (
            pd.to_datetime(predictions.train_label_end).dt.year
            >= predictions.test_year
        ).sum()
    )
    duplicates = int(
        predictions[["candidate_id", "signal_date", "ts_code"]].duplicated().sum()
    )
    audit = {
        "passed": bool(train_leaks == 0 and duplicates == 0),
        "training_label_year_leaks": train_leaks,
        "duplicate_predictions": duplicates,
        "test_years": sorted(int(value) for value in predictions.test_year.unique()),
        "event_gate_passed": bool(decision["passed"]),
        "portfolio_replay_authorized": bool(decision["passed"]),
    }
    output.mkdir(parents=True, exist_ok=True)
    for name, value in (
        ("group_metrics", group_metrics),
        ("comparisons", comparisons),
        ("yearly", yearly),
        ("model_coefficients", coefficients),
        ("matched_metrics", matched_metrics),
        ("matched_comparisons", matched_comparisons),
    ):
        value.to_csv(output / f"{name}.csv", index=False)
    (output / "decision.json").write_text(
        json.dumps(decision, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (output / "audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    manifest = {
        "version": STUDY_VERSION,
        "status": "complete",
        "candidate_id": CANDIDATE_ID,
        "data_version": data_version,
        "panel_files": [path.name for path in paths],
        "panel_sha256": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths
        },
        "parameters": {
            "first_test_year": 2021,
            "ridge_alpha": 10.0,
            "score_tail": 0.20,
            "style_group_minimum": 3,
            "bootstrap_samples": samples,
            "seed": seed,
        },
        "decision": decision,
        "audit": audit,
        "evidence_status": "retrospective walk-forward; all years have been observed",
    }
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return {"decision": decision, "audit": audit}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--panel-dir",
        type=Path,
        default=Path("data/quant/research_cache/signal-quality/5134ede546b4abcba879"),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("research/backtests/2026-10-01-d28-neutral-rank"),
    )
    parser.add_argument("--samples", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    print(json.dumps(run_study(
        panel_dir=args.panel_dir,
        output=args.output,
        samples=args.samples,
        seed=args.seed,
    ), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
