"""Walk-forward D4 breadth-gated and neutral-target signal study."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from core.quant.research.breadth_neutral_catalog import (
    BREADTH_TAIL,
    CANDIDATE_IDS,
)
from core.quant.research.breadth_neutral_panel import frozen_training_quantile
from core.quant.research.calendar_statistics import calendar_bootstrap, holm_adjust
from core.quant.data.repository import QuantRepository
from core.quant.research.context_factor_study import load_d0_inputs
from core.quant.research.signal_quality_catalog import FEATURES
from core.quant.research.signal_quality_model import fit_ridge
from core.quant.research.signal_quality_statistics import assign_frozen_tail


FEATURE_IDS = tuple(item.feature_id for item in FEATURES)
STUDY_VERSION = "breadth-neutral.d4.v1"


@dataclass(frozen=True)
class StudyConfig:
    database: Path
    d0_manifest: Path
    d2_manifest: Path
    d3_manifest: Path
    output: Path
    cache_dir: Path
    bootstrap_samples: int = 1000
    seed: int = 7


def _sql_path(path: Path) -> str:
    return str(Path(path).resolve()).replace("\\", "/").replace("'", "''")


def build_year_panel(
    connection: duckdb.DuckDBPyConnection,
    *,
    label_path: Path,
    feature_path: Path,
    d2_path: Path,
    year: int,
    database_alias: str = "q",
) -> pd.DataFrame:
    labels = _sql_path(label_path)
    features = _sql_path(feature_path)
    d2 = _sql_path(d2_path)
    query = f"""
        WITH base AS (
            SELECT e.signal_date, e.ts_code, e.industry, e.liquidity, e."B" AS is_signal,
                   CASE WHEN e.status='closed' THEN e.net_return_pct END AS complete,
                   b.total_mv
            FROM read_parquet('{labels}') e
            LEFT JOIN {database_alias}.raw_daily_basic b
              ON e.ts_code=b.ts_code AND CAST(e.signal_date AS DATE)=b.trade_date
            WHERE year(e.signal_date)={int(year)} AND e.period <> 'purged'
        ), ranked AS (
            SELECT *,
                   rank() OVER (PARTITION BY signal_date ORDER BY total_mv) AS mv_rank,
                   count(*) OVER (PARTITION BY signal_date, total_mv) AS mv_ties,
                   count(total_mv) OVER (PARTITION BY signal_date) AS mv_count,
                   rank() OVER (PARTITION BY signal_date ORDER BY liquidity) AS liq_rank,
                   count(*) OVER (PARTITION BY signal_date, liquidity) AS liq_ties,
                   count(liquidity) OVER (PARTITION BY signal_date) AS liq_count
            FROM base
        ), strata AS (
            SELECT *,
                   CAST(ceil(((mv_rank + (mv_ties-1)/2.0) / nullif(mv_count,0))*3) AS INTEGER) AS size_tercile,
                   CAST(ceil(((liq_rank + (liq_ties-1)/2.0) / nullif(liq_count,0))*3) AS INTEGER) AS liquidity_tercile
            FROM ranked
        ), controls AS (
            SELECT signal_date, industry, size_tercile, liquidity_tercile,
                   avg(complete) AS matched_control_mean,
                   count(complete) AS matched_control_count
            FROM strata
            WHERE NOT is_signal
            GROUP BY ALL
        ), signal_strata AS (
            SELECT signal_date, ts_code, size_tercile, liquidity_tercile
            FROM strata WHERE is_signal
        ), context AS (
            SELECT signal_date, ts_code, advancer_ratio, above_ma60_ratio
            FROM read_parquet('{d2}')
        )
        SELECT f.*, c.advancer_ratio, c.above_ma60_ratio,
               a.matched_control_mean, coalesce(a.matched_control_count, 0) AS matched_control_count,
               CASE WHEN a.matched_control_count > 0 AND f.status='closed'
                    THEN f.net_return_pct - a.matched_control_mean END AS matched_excess
        FROM read_parquet('{features}') f
        LEFT JOIN signal_strata s USING (signal_date, ts_code)
        LEFT JOIN controls a
          ON f.signal_date=a.signal_date
         AND f.industry IS NOT DISTINCT FROM a.industry
         AND s.size_tercile=a.size_tercile
         AND s.liquidity_tercile=a.liquidity_tercile
        LEFT JOIN context c USING (signal_date, ts_code)
        WHERE year(f.signal_date)={int(year)} AND f.period <> 'purged'
        ORDER BY f.signal_date, f.ts_code
    """
    return connection.execute(query).df()


def _require(frame: pd.DataFrame, columns: set[str]) -> None:
    missing = columns.difference(frame.columns)
    if missing:
        raise ValueError(f"missing D4 study columns: {sorted(missing)}")


def _outcomes(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.copy()
    closed = result.status.eq("closed")
    entered = result.entered.eq(True)
    raw = pd.to_numeric(result.net_return_pct, errors="coerce")
    result["complete"] = raw.where(closed)
    result["stress"] = np.select(
        [closed, entered & ~closed], [raw, -100.0], default=0.0
    )
    return result


def build_predictions(
    frame: pd.DataFrame,
    *,
    first_test_year: int = 2021,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    required = {
        "signal_date", "exit_date", "ts_code", "period", "status", "entered",
        "net_return_pct", "matched_excess", "advancer_ratio", *FEATURE_IDS,
    }
    _require(frame, required)
    work = _outcomes(frame)
    work["signal_date"] = pd.to_datetime(work.signal_date)
    work["exit_date"] = pd.to_datetime(work.exit_date, errors="coerce")
    years = sorted(
        int(year) for year in work.signal_date.dt.year.unique()
        if int(year) >= first_test_year
    )
    carry = [
        "signal_date", "ts_code", "period", "status", "entered", "complete",
        "stress", "matched_excess", "advancer_ratio",
        *[name for name in ("industry", "total_mv", "liquidity") if name in work],
    ]
    rows: list[pd.DataFrame] = []
    coefficient_rows: list[dict] = []
    for test_year in years:
        test_start = pd.Timestamp(test_year, 1, 1)
        training = work.loc[work.signal_date.lt(test_start)].copy()
        testing = work.loc[work.signal_date.dt.year.eq(test_year)].copy()
        if training.empty or testing.empty:
            continue
        threshold = frozen_training_quantile(
            work,
            "advancer_ratio",
            test_year=test_year,
            quantile=BREADTH_TAIL,
        )
        training = training.loc[
            pd.to_numeric(training.advancer_ratio, errors="coerce").ge(threshold)
        ]
        testing = testing.loc[
            pd.to_numeric(testing.advancer_ratio, errors="coerce").ge(threshold)
        ]
        if testing.empty:
            raise ValueError(f"no breadth-gated test events for {test_year}")
        model_training = training.loc[
            training.exit_date.lt(test_start)
            & pd.to_numeric(training.matched_excess, errors="coerce").notna()
        ].copy()
        if len(model_training) < 5:
            raise ValueError(f"insufficient purged D4 training labels for {test_year}")
        train_end = training.signal_date.max()
        train_label_end = model_training.exit_date.max()

        gate = testing.loc[:, carry].copy()
        gate["candidate_id"] = CANDIDATE_IDS[0]
        gate["candidate_score"] = pd.to_numeric(
            testing.advancer_ratio, errors="coerce"
        ).to_numpy()
        gate["score_group"] = "high"
        gate["breadth_threshold"] = threshold
        gate["test_year"] = test_year
        gate["train_end"] = train_end
        gate["train_label_end"] = train_label_end
        rows.append(gate)

        model = fit_ridge(
            model_training, FEATURE_IDS, target="matched_excess", alpha=10.0
        )
        training_score = pd.Series(model.predict(model_training), index=model_training.index)
        testing_score = pd.Series(model.predict(testing), index=testing.index)
        ridge = testing.loc[:, carry].copy()
        ridge["candidate_id"] = CANDIDATE_IDS[1]
        ridge["candidate_score"] = testing_score.to_numpy()
        ridge["score_group"] = assign_frozen_tail(
            testing_score, training_score
        ).to_numpy()
        ridge["breadth_threshold"] = threshold
        ridge["test_year"] = test_year
        ridge["train_end"] = train_end
        ridge["train_label_end"] = train_label_end
        rows.append(ridge)
        for feature_id, coefficient in zip(model.feature_ids, model.coefficients):
            coefficient_rows.append({
                "candidate_id": CANDIDATE_IDS[1],
                "test_year": test_year,
                "feature_id": feature_id,
                "coefficient": float(coefficient),
                "intercept": model.intercept,
                "alpha": model.alpha,
                "training_observations": len(model_training),
                "breadth_threshold": threshold,
                "train_label_end": train_label_end,
            })
    if not rows:
        raise ValueError("no D4 walk-forward test years are available")
    return pd.concat(rows, ignore_index=True), pd.DataFrame(coefficient_rows)


def _daily_effect(frame: pd.DataFrame, mode: str) -> pd.Series:
    work = frame.copy()
    work["matched_excess"] = pd.to_numeric(work.matched_excess, errors="coerce")
    if mode == "matched_universe":
        if work.candidate_id.iloc[0] == CANDIDATE_IDS[1]:
            work = work.loc[work.score_group.eq("high")]
        result = work.groupby("signal_date").matched_excess.mean().dropna()
    elif mode == "within_gate":
        work["side"] = np.where(work.score_group.eq("high"), "high", "rest")
        daily = work.groupby(["signal_date", "side"], observed=True).matched_excess.mean().unstack()
        if not {"high", "rest"}.issubset(daily.columns):
            return pd.Series(dtype=float, name=mode)
        result = (daily.high - daily.rest).dropna()
    else:
        raise ValueError(f"unknown comparison mode: {mode}")
    result.name = mode
    return result


def _comparison_tables(
    predictions: pd.DataFrame,
    calendar,
    *,
    samples: int,
    seed: int,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    modes = {
        CANDIDATE_IDS[0]: ("matched_universe",),
        CANDIDATE_IDS[1]: ("within_gate", "matched_universe"),
    }
    comparisons, yearly_rows, daily_rows = [], [], []
    dates = pd.DatetimeIndex(calendar)
    for candidate, candidate_frame in predictions.groupby("candidate_id"):
        for mode in modes[candidate]:
            daily = _daily_effect(candidate_frame, mode)
            for when, effect in daily.items():
                daily_rows.append({
                    "candidate_id": candidate,
                    "comparison_mode": mode,
                    "signal_date": when,
                    "effect": effect,
                })
            yearly = daily.groupby(daily.index.year).mean()
            for year, estimate in yearly.items():
                yearly_rows.append({
                    "candidate_id": candidate,
                    "comparison_mode": mode,
                    "year": int(year),
                    "estimate": float(estimate),
                })
            for block_length in (20, 40):
                result = calendar_bootstrap(
                    daily,
                    dates,
                    samples=samples,
                    seed=seed,
                    block_length=block_length,
                )
                comparisons.append({
                    "candidate_id": candidate,
                    "comparison_mode": mode,
                    "positive_years": int(yearly.gt(0).sum()),
                    "total_years": int(len(yearly)),
                    **result,
                })
    result = pd.DataFrame(comparisons)
    primary = (
        result.requested_block_length.eq(20)
        & (
            (result.candidate_id.eq(CANDIDATE_IDS[0]) & result.comparison_mode.eq("matched_universe"))
            | (result.candidate_id.eq(CANDIDATE_IDS[1]) & result.comparison_mode.eq("within_gate"))
        )
    )
    result["p_holm"] = np.nan
    result.loc[primary, "p_holm"] = holm_adjust(result.loc[primary, "p_centered"].tolist())
    return result, pd.DataFrame(yearly_rows), pd.DataFrame(daily_rows)


def _cards(comparisons: pd.DataFrame, yearly: pd.DataFrame) -> pd.DataFrame:
    rows = []
    primary_modes = {
        CANDIDATE_IDS[0]: "matched_universe",
        CANDIDATE_IDS[1]: "within_gate",
    }
    for candidate in CANDIDATE_IDS:
        mode = primary_modes[candidate]
        primary = comparisons.loc[
            comparisons.candidate_id.eq(candidate)
            & comparisons.comparison_mode.eq(mode)
            & comparisons.requested_block_length.eq(20)
        ].iloc[0]
        sensitivity = comparisons.loc[
            comparisons.candidate_id.eq(candidate)
            & comparisons.comparison_mode.eq(mode)
            & comparisons.requested_block_length.eq(40)
        ].iloc[0]
        annual = yearly.loc[
            yearly.candidate_id.eq(candidate) & yearly.comparison_mode.eq(mode), "estimate"
        ]
        drop_best = float((annual.sum() - annual.max()) / (len(annual) - 1)) if len(annual) > 1 else np.nan
        effect_minimum = 0.50 if candidate == CANDIDATE_IDS[0] else 0.30
        gates = {
            "effect_gate": float(primary.estimate) >= effect_minimum,
            "interval_gate": float(primary.lower) > 0,
            "holm_gate": float(primary.p_holm) < 0.05,
            "year_gate": int(primary.positive_years) >= 5 and int(primary.total_years) >= 6,
            "drop_best_gate": np.isfinite(drop_best) and drop_best > 0.20,
            "block40_gate": float(sensitivity.lower) >= -0.10,
        }
        matched_gate = True
        matched_effect = float(primary.estimate)
        if candidate == CANDIDATE_IDS[1]:
            matched = comparisons.loc[
                comparisons.candidate_id.eq(candidate)
                & comparisons.comparison_mode.eq("matched_universe")
                & comparisons.requested_block_length.eq(20)
            ].iloc[0]
            matched_effect = float(matched.estimate)
            matched_gate = matched_effect >= 0.50
        gates["matched_effect_gate"] = matched_gate
        rows.append({
            "candidate_id": candidate,
            "classification": "event_selected" if all(gates.values()) else (
                "watch" if float(primary.estimate) > 0 else "rejected"
            ),
            "comparison_mode": mode,
            "effect_pct_points": primary.estimate,
            "matched_effect_pct_points": matched_effect,
            "lower": primary.lower,
            "upper": primary.upper,
            "p_holm": primary.p_holm,
            "positive_years": primary.positive_years,
            "total_years": primary.total_years,
            "drop_best_effect": drop_best,
            **gates,
        })
    return pd.DataFrame(rows)


def validate_outputs(outputs: dict) -> dict[str, object]:
    predictions = outputs["predictions"]
    comparisons = outputs["comparisons"]
    cards = outputs["cards"]
    duplicates = int(predictions[["candidate_id", "signal_date", "ts_code"]].duplicated().sum())
    train_leaks = int((pd.to_datetime(predictions.train_end).dt.year >= predictions.test_year).sum())
    label_leaks = int((pd.to_datetime(predictions.train_label_end).dt.year >= predictions.test_year).sum())
    years = set(predictions.test_year.astype(int))
    complete = all(
        set(group.test_year.astype(int)) == years
        for _, group in predictions.groupby("candidate_id")
    )
    primary = comparisons.loc[
        comparisons.requested_block_length.eq(20)
        & (
            (comparisons.candidate_id.eq(CANDIDATE_IDS[0]) & comparisons.comparison_mode.eq("matched_universe"))
            | (comparisons.candidate_id.eq(CANDIDATE_IDS[1]) & comparisons.comparison_mode.eq("within_gate"))
        )
    ]
    passed = (
        set(predictions.candidate_id) == set(CANDIDATE_IDS)
        and set(cards.candidate_id) == set(CANDIDATE_IDS)
        and duplicates == 0
        and train_leaks == 0
        and label_leaks == 0
        and complete
        and len(primary) == 2
        and pd.to_numeric(primary.observed_dates, errors="coerce").gt(0).all()
    )
    return {
        "passed": bool(passed),
        "prediction_rows": int(len(predictions)),
        "duplicate_predictions": duplicates,
        "training_year_leaks": train_leaks,
        "training_label_year_leaks": label_leaks,
        "test_years": sorted(years),
        "candidates_with_complete_years": int(complete) * len(CANDIDATE_IDS),
    }


def run_analysis(
    frame: pd.DataFrame,
    *,
    calendar,
    output: Path,
    samples: int = 1000,
    seed: int = 7,
    first_test_year: int = 2021,
) -> dict:
    predictions, coefficients = build_predictions(frame, first_test_year=first_test_year)
    comparisons, yearly, daily = _comparison_tables(
        predictions, calendar, samples=samples, seed=seed
    )
    cards = _cards(comparisons, yearly)
    outputs = {
        "predictions": predictions,
        "model_coefficients": coefficients,
        "comparisons": comparisons,
        "yearly": yearly,
        "paired_daily": daily,
        "cards": cards,
    }
    audit = validate_outputs(outputs)
    outputs["audit"] = audit
    target = Path(output)
    target.mkdir(parents=True, exist_ok=True)
    for name, value in outputs.items():
        if name != "predictions" and isinstance(value, pd.DataFrame):
            value.to_csv(target / f"{name}.csv", index=False)
    (target / "audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if not audit["passed"]:
        raise AssertionError("D4 output audit failed")
    return outputs


def _load_complete_manifest(path: Path, label: str) -> dict:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if value.get("status") != "complete":
        raise ValueError(f"{label} manifest must be complete")
    return value


def _signature(paths: list[Path], payload: dict) -> str:
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode())
    for path in paths:
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _load_or_build_panel(
    config: StudyConfig,
    d0: dict,
    d2: dict,
    d3: dict,
) -> tuple[pd.DataFrame, Path]:
    signature = _signature(
        [
            Path(__file__),
            Path(__file__).with_name("breadth_neutral_panel.py"),
            Path(__file__).with_name("breadth_neutral_catalog.py"),
        ],
        {
            "version": STUDY_VERSION,
            "d0": d0["signature"],
            "d2": d2["panel_signature"],
            "d3": d3["report_signature"],
            "contract": "full-universe-date-industry-size-liquidity.v1",
        },
    )
    cache = config.cache_dir / signature[:20]
    cache.mkdir(parents=True, exist_ok=True)
    years = range(2016, 2027)
    targets = [cache / f"panel-{year}.parquet" for year in years]
    label_glob = Path(d0["cache"]) / "batch-*.parquet"
    d2_cache = Path(d2["panel_cache"])
    d3_cache = Path(d3["feature_cache"])
    connection = duckdb.connect()
    database = _sql_path(config.database)
    connection.execute(f"ATTACH '{database}' AS q (READ_ONLY)")
    try:
        for year, target in zip(years, targets):
            if target.exists():
                continue
            panel = build_year_panel(
                connection,
                label_path=label_glob,
                feature_path=d3_cache / f"features-{year}.parquet",
                d2_path=d2_cache / f"double5-panel-{year}.parquet",
                year=year,
            )
            temporary = target.with_suffix(".tmp.parquet")
            panel.to_parquet(temporary, index=False)
            temporary.replace(target)
            print(json.dumps({"stage": "panel", "year": year, "rows": len(panel)}, ensure_ascii=False), flush=True)
    finally:
        connection.close()
    return pd.concat([pd.read_parquet(path) for path in targets], ignore_index=True), cache


def run_study(config: StudyConfig) -> dict:
    d0, _ = load_d0_inputs(config.d0_manifest)
    d2 = _load_complete_manifest(config.d2_manifest, "D2")
    d3 = _load_complete_manifest(config.d3_manifest, "D3")
    if d2.get("d0_signature") != d0.get("signature"):
        raise ValueError("D2 and D0 signatures disagree")
    if d3.get("d0_signature") != d0.get("signature"):
        raise ValueError("D3 and D0 signatures disagree")
    panel, cache = _load_or_build_panel(config, d0, d2, d3)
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
        "version": STUDY_VERSION,
        "status": "running",
        "config": {
            key: str(value) if isinstance(value, Path) else value
            for key, value in asdict(config).items()
        },
        "d0_signature": d0["signature"],
        "d2_signature": d2["panel_signature"],
        "d3_signature": d3["report_signature"],
        "panel_cache": str(cache.resolve()),
        "candidate_ids": list(CANDIDATE_IDS),
        "feature_ids": list(FEATURE_IDS),
        "evidence_status": "retrospective; all historical periods have been examined",
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    outputs = run_analysis(
        panel,
        calendar=calendar,
        output=config.output,
        samples=config.bootstrap_samples,
        seed=config.seed,
    )
    selected = outputs["cards"].classification.eq("event_selected")
    manifest.update({
        "status": "complete",
        "audit": outputs["audit"],
        "event_selected_candidates": outputs["cards"].loc[selected, "candidate_id"].tolist(),
        "portfolio_status": "eligible" if selected.any() else "not_run_event_gate_failed",
        "report_signature": _signature(
            [Path(__file__)],
            {"d0": d0["signature"], "d2": d2["panel_signature"], "d3": d3["report_signature"]},
        ),
    })
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"stage": "complete", "output": str(config.output.resolve())}, ensure_ascii=False), flush=True)
    return outputs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--d0-manifest", required=True, type=Path)
    parser.add_argument("--d2-manifest", required=True, type=Path)
    parser.add_argument("--d3-manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cache-dir", required=True, type=Path)
    parser.add_argument("--bootstrap-samples", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=7)
    values = parser.parse_args()
    run_study(StudyConfig(
        values.db,
        values.d0_manifest,
        values.d2_manifest,
        values.d3_manifest,
        values.output,
        values.cache_dir,
        values.bootstrap_samples,
        values.seed,
    ))


if __name__ == "__main__":
    main()
