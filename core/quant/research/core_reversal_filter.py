"""D7 frozen four-factor quality filter for the three legacy entry signals."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from core.quant.research.calendar_statistics import calendar_bootstrap, holm_adjust
from core.quant.data.repository import QuantRepository
from core.quant.research.base_signal_attribution import select_nonoverlapping


SIGNAL_IDS = ("double5", "b1_v2", "brick_strong")
CORE_FACTORS = {
    "return_10": "low",
    "recent_volume_spike": "low",
    "gap_pct": "high",
    "body_pct": "low",
}
STUDY_VERSION = "core-reversal-filter.d7.v1"


@dataclass(frozen=True)
class StudyConfig:
    database: Path
    d6_manifest: Path
    d5_manifest: Path
    output: Path
    cache_dir: Path
    bootstrap_samples: int = 1000
    seed: int = 7


def score_panel(panel: pd.DataFrame) -> pd.DataFrame:
    required = {"ts_code", "trade_date", "industry", *CORE_FACTORS}
    missing = required.difference(panel.columns)
    if missing:
        raise ValueError(f"missing D7 score columns: {sorted(missing)}")
    result = panel.loc[:, ["ts_code", "trade_date", "industry"]].copy()
    result["trade_date"] = pd.to_datetime(result["trade_date"])
    groups = [result["trade_date"], result["industry"]]
    component_columns = []
    for factor_id, direction in CORE_FACTORS.items():
        values = pd.to_numeric(panel[factor_id], errors="coerce").replace(
            [np.inf, -np.inf], np.nan
        )
        column = f"component_{factor_id}"
        result[column] = values.groupby(groups, dropna=False).rank(
            pct=True,
            method="average",
            ascending=direction == "high",
        )
        component_columns.append(column)
    result["valid_components"] = result[component_columns].notna().sum(axis=1)
    result["core_score"] = result[component_columns].mean(axis=1, skipna=True)
    result.loc[result.valid_components.lt(3), "core_score"] = np.nan
    valid_industry = result.industry.notna() & result.industry.astype(str).ne("")
    result.loc[~valid_industry, "core_score"] = np.nan
    result["quality_percentile"] = result["core_score"].groupby(
        [result.trade_date, result.industry],
        dropna=False,
    ).rank(pct=True, method="average", ascending=True)
    result["quality_hit"] = result.quality_percentile.ge(0.80).fillna(False)
    if result[["ts_code", "trade_date"]].duplicated().any():
        raise ValueError("D7 scores must be unique by stock and date")
    return result


def _profit_factor(values: pd.Series) -> float:
    gains = float(values[values > 0].sum())
    losses = float(-values[values < 0].sum())
    if losses > 0:
        return gains / losses
    return np.inf if gains > 0 else np.nan


def quality_percentiles_valid(values: pd.Series) -> bool:
    numeric = pd.to_numeric(values, errors="coerce").dropna()
    return bool(numeric.between(0, 1, inclusive="both").all())


def analyze_filtered_events(
    events: pd.DataFrame,
    *,
    calendar: pd.DatetimeIndex,
    samples: int = 1000,
    seed: int = 7,
    minimum_events: int = 300,
    minimum_dates: int = 100,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    required = {
        "signal_id", "signal_date", "ts_code", "slot_return",
        "strict_excess", "quality_hit",
    }
    missing = required.difference(events.columns)
    if missing:
        raise ValueError(f"missing D7 event columns: {sorted(missing)}")
    frame = events.copy()
    frame["signal_date"] = pd.to_datetime(frame["signal_date"])
    frame = frame.loc[frame.signal_date.isin(calendar)]
    rows: list[dict[str, object]] = []
    daily_rows: list[dict[str, object]] = []
    yearly_rows: list[dict[str, object]] = []
    for signal_id in SIGNAL_IDS:
        signal = frame.loc[frame.signal_id.eq(signal_id)]
        high = signal.loc[signal.quality_hit.fillna(False)]
        returns = pd.to_numeric(high.slot_return, errors="coerce").dropna()
        strict_daily = (
            pd.to_numeric(high.strict_excess, errors="coerce")
            .groupby(high.signal_date)
            .mean()
            .dropna()
        )
        all_daily = (
            pd.to_numeric(signal.slot_return, errors="coerce")
            .groupby(signal.signal_date)
            .mean()
        )
        high_daily = (
            pd.to_numeric(high.slot_return, errors="coerce")
            .groupby(high.signal_date)
            .mean()
        )
        incremental = (high_daily - all_daily).dropna()
        strict_primary = calendar_bootstrap(
            strict_daily,
            calendar,
            samples=samples,
            seed=seed,
            block_length=20,
        )
        strict_sensitivity = calendar_bootstrap(
            strict_daily,
            calendar,
            samples=samples,
            seed=seed,
            block_length=40,
        )
        incremental_result = calendar_bootstrap(
            incremental,
            calendar,
            samples=samples,
            seed=seed,
            block_length=20,
        )
        yearly = strict_daily.groupby(strict_daily.index.year).mean()
        for year, value in yearly.items():
            yearly_rows.append(
                {
                    "signal_id": signal_id,
                    "year": int(year),
                    "strict_effect": float(value),
                }
            )
        for metric, values in (
            ("strict_excess", strict_daily),
            ("incremental_vs_base", incremental),
        ):
            for when, value in values.items():
                daily_rows.append(
                    {
                        "signal_id": signal_id,
                        "signal_date": when,
                        "metric": metric,
                        "value": float(value),
                    }
                )
        drop_best = (
            float((yearly.sum() - yearly.max()) / (len(yearly) - 1))
            if len(yearly) > 1
            else np.nan
        )
        rows.append(
            {
                "signal_id": signal_id,
                "base_events": int(len(signal)),
                "selected_events": int(len(high)),
                "selected_dates": int(high.signal_date.nunique()),
                "average_return": float(returns.mean()) if len(returns) else np.nan,
                "win_rate": float(returns.gt(0).mean()) if len(returns) else np.nan,
                "profit_factor": _profit_factor(returns),
                "strict_effect": strict_primary["estimate"],
                "strict_lower": strict_primary["lower"],
                "strict_upper": strict_primary["upper"],
                "strict_p": strict_primary["p_centered"],
                "positive_years": int(yearly.gt(0).sum()),
                "total_years": int(len(yearly)),
                "drop_best_effect": drop_best,
                "block40_lower": strict_sensitivity["lower"],
                "incremental_effect": incremental_result["estimate"],
                "incremental_lower": incremental_result["lower"],
                "incremental_upper": incremental_result["upper"],
            }
        )
    cards = pd.DataFrame(rows)
    cards["strict_p_holm"] = holm_adjust(cards.strict_p.tolist())
    cards["sample_gate"] = (
        cards.selected_events.ge(minimum_events)
        & cards.selected_dates.ge(minimum_dates)
    )
    cards["absolute_gate"] = (
        cards.average_return.gt(0.50)
        & cards.win_rate.gt(0.45)
        & cards.profit_factor.gt(1.10)
    )
    cards["matched_gate"] = (
        cards.strict_effect.gt(0.20)
        & cards.strict_lower.gt(0)
        & cards.strict_p_holm.lt(0.05)
    )
    cards["year_gate"] = cards.positive_years.ge(5) & cards.total_years.ge(6)
    cards["drop_best_gate"] = cards.drop_best_effect.gt(0)
    cards["block40_gate"] = cards.block40_lower.ge(-0.10)
    cards["incremental_gate"] = (
        cards.incremental_effect.gt(0) & cards.incremental_lower.gt(0)
    )
    gates = [
        "sample_gate", "absolute_gate", "matched_gate", "year_gate",
        "drop_best_gate", "block40_gate", "incremental_gate",
    ]
    cards["all_event_gates"] = cards[gates].all(axis=1)
    cards["classification"] = np.where(
        cards.all_event_gates,
        "event_selected",
        "event_rejected",
    )
    return cards, pd.DataFrame(daily_rows), pd.DataFrame(yearly_rows)


def _sql_path(path: str | Path) -> str:
    return str(path).replace("\\", "/").replace("'", "''")


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".partial.parquet")
    frame.to_parquet(temporary, index=False, compression="zstd")
    temporary.replace(path)


def _load_events(
    *,
    label_glob: Path,
    b1_path: Path,
    brick_path: Path,
) -> pd.DataFrame:
    connection = duckdb.connect()
    try:
        labels = _sql_path(label_glob)
        b1 = _sql_path(b1_path)
        brick = _sql_path(brick_path)
        raw = connection.execute(
            f"""
            WITH events AS (
                SELECT * FROM read_parquet('{labels}')
            ), b1_hits AS (
                SELECT ts_code, trade_date AS signal_date
                FROM read_parquet('{b1}') WHERE entry_hit
            ), brick_hits AS (
                SELECT ts_code, trade_date AS signal_date
                FROM read_parquet('{brick}') WHERE strong_entry_signal
            )
            SELECT 'double5' AS signal_id, e.*
            FROM events e WHERE raw_hit
            UNION ALL BY NAME
            SELECT 'b1_v2' AS signal_id, e.*
            FROM events e JOIN b1_hits h USING (ts_code, signal_date)
            UNION ALL BY NAME
            SELECT 'brick_strong' AS signal_id, e.*
            FROM events e JOIN brick_hits h USING (ts_code, signal_date)
            ORDER BY signal_id, ts_code, signal_date
            """
        ).df()
    finally:
        connection.close()
    selected = select_nonoverlapping(raw)
    selected = selected.loc[selected.selected].copy()
    selected["signal_date"] = pd.to_datetime(selected["signal_date"])
    selected["slot_return"] = np.where(
        selected.status.eq("closed"),
        pd.to_numeric(selected.net_return_pct, errors="coerce"),
        np.where(selected.entered.fillna(False), -100.0, 0.0),
    )
    return selected


def _score_d6_panels(d6: dict, cache: Path) -> pd.DataFrame:
    score_paths = []
    d6_cache = Path(d6["cache"])
    for year in range(2016, 2027):
        target = cache / f"scores-{year}.parquet"
        score_paths.append(target)
        if target.exists():
            continue
        panel = pd.read_parquet(
            d6_cache / f"panel-{year}.parquet",
            columns=[
                "ts_code", "trade_date", "industry", "strict_excess",
                *CORE_FACTORS,
            ],
        )
        scores = score_panel(panel)
        scores["strict_excess"] = pd.to_numeric(panel.strict_excess, errors="coerce")
        _atomic_parquet(scores, target)
        print(
            json.dumps(
                {"stage": "score", "year": year, "rows": len(scores)},
                ensure_ascii=False,
            ),
            flush=True,
        )
    return pd.concat([pd.read_parquet(path) for path in score_paths], ignore_index=True)


def run_study(config: StudyConfig) -> dict[str, object]:
    d6 = json.loads(config.d6_manifest.read_text(encoding="utf-8"))
    d5 = json.loads(config.d5_manifest.read_text(encoding="utf-8"))
    if d6.get("status") != "complete" or d5.get("status") != "complete":
        raise ValueError("D5 and D6 manifests must be complete")
    d0_path = Path(str(d5["config"]["d0_manifest"]))
    d0 = json.loads(d0_path.read_text(encoding="utf-8"))
    label_glob = Path(d0["cache"]) / "batch-*.parquet"
    b1_path = Path(str(d5["config"]["b1_cache"]))
    brick_path = Path(str(d5["config"]["brick_cache"]))
    inputs = {
        "d0": d0["signature"],
        "d6": d6["signature"],
        "b1": _file_hash(b1_path),
        "brick": _file_hash(brick_path),
        "code": _file_hash(Path(__file__)),
    }
    signature = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    cache = config.cache_dir / signature[:20]
    cache.mkdir(parents=True, exist_ok=True)
    config.output.mkdir(parents=True, exist_ok=True)
    manifest_path = config.output / "manifest.json"
    manifest: dict[str, object] = {
        "version": STUDY_VERSION,
        "status": "running",
        "signature": signature,
        "config": {
            key: str(value) if isinstance(value, Path) else value
            for key, value in asdict(config).items()
        },
        "inputs": inputs,
        "cache": str(cache.resolve()),
        "score_definition": {
            "factors": CORE_FACTORS,
            "weight": "equal_25_percent",
            "minimum_components": 3,
            "threshold": "same-date same-industry percentile >= 0.80",
        },
        "evidence_status": "retrospective walk-forward; historical periods have been examined",
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    scores = _score_d6_panels(d6, cache)
    event_path = cache / "selected-events.parquet"
    if event_path.exists():
        events = pd.read_parquet(event_path)
    else:
        events = _load_events(
            label_glob=label_glob,
            b1_path=b1_path,
            brick_path=brick_path,
        )
        _atomic_parquet(events, event_path)
    scored = events.merge(
        scores.loc[
            :,
            [
                "ts_code", "trade_date", "core_score", "quality_percentile",
                "quality_hit", "valid_components", "strict_excess",
            ],
        ],
        left_on=["ts_code", "signal_date"],
        right_on=["ts_code", "trade_date"],
        how="left",
        validate="many_to_one",
    ).drop(columns=["trade_date"])
    scored["quality_hit"] = scored.quality_hit.fillna(False).astype(bool)
    scored = scored.loc[
        scored.signal_date.dt.year.between(2021, 2026)
        & scored.period.ne("purged")
    ].copy()
    repository = QuantRepository(config.database, read_only=True)
    try:
        calendar = pd.DatetimeIndex(
            repository.load_trade_dates(
                pd.Timestamp("2021-01-01").date(),
                pd.Timestamp("2026-08-27").date(),
            )
        )
    finally:
        repository.close()
    cards, daily, yearly = analyze_filtered_events(
        scored,
        calendar=calendar,
        samples=config.bootstrap_samples,
        seed=config.seed,
    )
    cards.to_csv(config.output / "signal_cards.csv", index=False)
    daily.to_csv(config.output / "daily.csv", index=False)
    yearly.to_csv(config.output / "yearly.csv", index=False)
    _atomic_parquet(scored, config.output / "events.parquet")
    duplicates = int(scored[["signal_id", "ts_code", "signal_date"]].duplicated().sum())
    audit = {
        "passed": bool(
            set(cards.signal_id) == set(SIGNAL_IDS)
            and duplicates == 0
            and quality_percentiles_valid(scored.quality_percentile)
        ),
        "event_rows": int(len(scored)),
        "duplicate_events": duplicates,
        "scored_rows": int(scored.quality_percentile.notna().sum()),
        "selected_signals": cards.loc[
            cards.classification.eq("event_selected"), "signal_id"
        ].tolist(),
    }
    (config.output / "audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    if not audit["passed"]:
        raise AssertionError("D7 output audit failed")
    manifest.update(
        {
            "status": "complete",
            "audit": audit,
            "selected_signals": audit["selected_signals"],
            "portfolio_status": (
                "pending_event_gate_passed"
                if audit["selected_signals"]
                else "not_run_event_gate_failed"
            ),
        }
    )
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(
        json.dumps(
            {"stage": "complete", "selected": audit["selected_signals"]},
            ensure_ascii=False,
        ),
        flush=True,
    )
    return {"cards": cards, "daily": daily, "yearly": yearly, "audit": audit}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--d6-manifest", required=True, type=Path)
    parser.add_argument("--d5-manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cache-dir", required=True, type=Path)
    parser.add_argument("--bootstrap-samples", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=7)
    values = parser.parse_args()
    run_study(
        StudyConfig(
            values.db,
            values.d6_manifest,
            values.d5_manifest,
            values.output,
            values.cache_dir,
            values.bootstrap_samples,
            values.seed,
        )
    )


if __name__ == "__main__":
    main()
