"""D8 single-factor transfer matrix for the three legacy entry signals."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import duckdb

from core.quant.data.repository import QuantRepository
from core.quant.research.calendar_statistics import calendar_bootstrap, holm_adjust
from core.quant.research.factor_census_statistics import benjamini_hochberg


SIGNAL_IDS = ("double5", "b1_v2", "brick_strong")
FACTOR_IDS = ("return_10", "recent_volume_spike", "gap_pct", "body_pct")
CANDIDATE_IDS = tuple(
    f"{signal_id}__{factor_id}"
    for signal_id in SIGNAL_IDS
    for factor_id in FACTOR_IDS
)
STUDY_VERSION = "factor-transfer-matrix.d8.v1"


@dataclass(frozen=True)
class StudyConfig:
    database: Path
    d7_manifest: Path
    output: Path
    bootstrap_samples: int = 1000
    seed: int = 7


def _sql_path(path: str | object) -> str:
    return str(path).replace("\\", "/").replace("'", "''")


def load_scored_events(cache_dir) -> pd.DataFrame:
    """Join D7's all-period event cache to its point-in-time factor scores."""
    event_path = cache_dir / "selected-events.parquet"
    score_glob = cache_dir / "scores-*.parquet"
    if not event_path.exists() or not list(cache_dir.glob("scores-*.parquet")):
        raise FileNotFoundError("D7 cache must contain selected events and score files")
    connection = duckdb.connect()
    try:
        result = connection.execute(
            f"""
            SELECT e.*, s.strict_excess,
                   s.component_return_10,
                   s.component_recent_volume_spike,
                   s.component_gap_pct,
                   s.component_body_pct
            FROM read_parquet('{_sql_path(event_path)}') e
            LEFT JOIN read_parquet('{_sql_path(score_glob)}') s
              ON e.ts_code = s.ts_code AND e.signal_date = s.trade_date
            WHERE COALESCE(e.period, '') <> 'purged'
            ORDER BY e.signal_id, e.ts_code, e.signal_date
            """
        ).df()
    finally:
        connection.close()
    result["signal_date"] = pd.to_datetime(result.signal_date)
    keys = ["signal_id", "ts_code", "signal_date"]
    if result[keys].duplicated().any():
        raise ValueError("D8 scored events must be unique by signal, stock and date")
    return result


def expand_transfer_candidates(frame: pd.DataFrame) -> pd.DataFrame:
    """Expand every signal event into the four preregistered factor hypotheses."""
    required = {
        "signal_id", "ts_code", "signal_date", "slot_return", "strict_excess",
        *(f"component_{factor_id}" for factor_id in FACTOR_IDS),
    }
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"missing D8 transfer columns: {sorted(missing)}")
    unknown = set(frame.signal_id.dropna().unique()).difference(SIGNAL_IDS)
    if unknown:
        raise ValueError(f"unknown D8 signals: {sorted(unknown)}")
    parts: list[pd.DataFrame] = []
    for factor_id in FACTOR_IDS:
        part = frame.copy()
        part["factor_id"] = factor_id
        part["candidate_id"] = part.signal_id.astype(str) + "__" + factor_id
        values = pd.to_numeric(part[f"component_{factor_id}"], errors="coerce")
        part["factor_score"] = values
        part["factor_hit"] = values.ge(0.80).fillna(False)
        parts.append(part)
    result = pd.concat(parts, ignore_index=True)
    result["signal_date"] = pd.to_datetime(result.signal_date)
    return result


def _profit_factor(values: pd.Series) -> float:
    numeric = pd.to_numeric(values, errors="coerce").dropna()
    gains = float(numeric[numeric > 0].sum())
    losses = float(-numeric[numeric < 0].sum())
    if losses > 0:
        return gains / losses
    return np.inf if gains > 0 else np.nan


def _daily_mean(frame: pd.DataFrame, column: str) -> pd.Series:
    values = pd.to_numeric(frame[column], errors="coerce")
    return values.groupby(frame.signal_date).mean().dropna().sort_index()


def _year_summary(values: pd.Series) -> tuple[int, int, float]:
    yearly = values.groupby(values.index.year).mean()
    drop_best = (
        float((yearly.sum() - yearly.max()) / (len(yearly) - 1))
        if len(yearly) > 1
        else np.nan
    )
    return int(yearly.gt(0).sum()), int(len(yearly)), drop_best


def analyze_transfer_matrix(
    expanded: pd.DataFrame,
    *,
    calendar: pd.DatetimeIndex,
    candidate_ids: tuple[str, ...] = CANDIDATE_IDS,
    samples: int = 1000,
    seed: int = 7,
    discovery_min_events: int = 100,
    discovery_min_dates: int = 50,
    confirmation_min_events: int = 300,
    confirmation_min_dates: int = 100,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Apply the frozen discovery and confirmation gates to all 12 pairs."""
    required = {
        "candidate_id", "signal_id", "factor_id", "signal_date", "ts_code",
        "slot_return", "strict_excess", "factor_hit",
    }
    missing = required.difference(expanded.columns)
    if missing:
        raise ValueError(f"missing D8 analysis columns: {sorted(missing)}")
    frame = expanded.copy()
    frame["signal_date"] = pd.to_datetime(frame.signal_date)
    discovery_calendar = calendar[calendar.year <= 2020]
    confirmation_calendar = calendar[calendar.year >= 2021]
    cards: list[dict[str, object]] = []
    daily_rows: list[dict[str, object]] = []
    yearly_rows: list[dict[str, object]] = []

    for candidate_id in candidate_ids:
        candidate = frame.loc[frame.candidate_id.eq(candidate_id)]
        row: dict[str, object] = {
            "candidate_id": candidate_id,
            "signal_id": candidate_id.split("__", 1)[0],
            "factor_id": candidate_id.split("__", 1)[1],
        }
        period_values: dict[str, dict[str, object]] = {}
        for period, period_calendar in (
            ("discovery", discovery_calendar),
            ("confirmation", confirmation_calendar),
        ):
            period_frame = candidate.loc[candidate.signal_date.isin(period_calendar)]
            hit = period_frame.loc[period_frame.factor_hit.fillna(False)]
            returns = pd.to_numeric(hit.slot_return, errors="coerce").dropna()
            strict_daily = _daily_mean(hit, "strict_excess")
            base_daily = _daily_mean(period_frame, "slot_return")
            hit_daily = _daily_mean(hit, "slot_return")
            incremental_daily = (hit_daily - base_daily).dropna()
            strict = calendar_bootstrap(
                strict_daily, period_calendar, samples=samples, seed=seed,
                block_length=20,
            )
            incremental = calendar_bootstrap(
                incremental_daily, period_calendar, samples=samples, seed=seed,
                block_length=20,
            )
            block40 = calendar_bootstrap(
                strict_daily, period_calendar, samples=samples, seed=seed,
                block_length=40,
            )
            positive_years, total_years, drop_best = _year_summary(strict_daily)
            prefix = "disc" if period == "discovery" else "conf"
            row.update(
                {
                    f"{prefix}_base_events": int(len(period_frame)),
                    f"{prefix}_hit_events": int(len(hit)),
                    f"{prefix}_hit_dates": int(hit.signal_date.nunique()),
                    f"{prefix}_average_return": (
                        float(returns.mean()) if len(returns) else np.nan
                    ),
                    f"{prefix}_win_rate": (
                        float(returns.gt(0).mean()) if len(returns) else np.nan
                    ),
                    f"{prefix}_profit_factor": _profit_factor(returns),
                    f"{prefix}_strict_effect": strict["estimate"],
                    f"{prefix}_strict_lower": strict["lower"],
                    f"{prefix}_strict_upper": strict["upper"],
                    f"{prefix}_strict_p": strict["p_centered"],
                    f"{prefix}_positive_years": positive_years,
                    f"{prefix}_total_years": total_years,
                    f"{prefix}_drop_best_effect": drop_best,
                    f"{prefix}_block40_lower": block40["lower"],
                    f"{prefix}_incremental_effect": incremental["estimate"],
                    f"{prefix}_incremental_lower": incremental["lower"],
                    f"{prefix}_incremental_upper": incremental["upper"],
                }
            )
            period_values[period] = {
                "strict": strict_daily,
                "incremental": incremental_daily,
            }
            for metric, values in period_values[period].items():
                for when, value in values.items():
                    daily_rows.append(
                        {
                            "candidate_id": candidate_id,
                            "period": period,
                            "signal_date": when,
                            "metric": metric,
                            "value": float(value),
                        }
                    )
            yearly = strict_daily.groupby(strict_daily.index.year).mean()
            for year, value in yearly.items():
                yearly_rows.append(
                    {
                        "candidate_id": candidate_id,
                        "period": period,
                        "year": int(year),
                        "strict_effect": float(value),
                    }
                )
        cards.append(row)

    result = pd.DataFrame(cards)
    result["disc_q"] = benjamini_hochberg(result.disc_strict_p.tolist())
    result["discovery_sample_gate"] = (
        result.disc_hit_events.ge(discovery_min_events)
        & result.disc_hit_dates.ge(discovery_min_dates)
    )
    result["discovery_effect_gate"] = result.disc_strict_effect.gt(0)
    result["discovery_year_gate"] = (
        result.disc_positive_years.ge(4) & result.disc_total_years.ge(5)
    )
    result["discovery_fdr_gate"] = result.disc_q.le(0.10)
    discovery_gates = [
        "discovery_sample_gate", "discovery_effect_gate",
        "discovery_year_gate", "discovery_fdr_gate",
    ]
    result["discovery_pass"] = result[discovery_gates].all(axis=1)

    result["conf_p_holm"] = np.nan
    eligible = result.discovery_pass
    if eligible.any():
        result.loc[eligible, "conf_p_holm"] = holm_adjust(
            result.loc[eligible, "conf_strict_p"].tolist()
        )
    result["confirmation_sample_gate"] = (
        result.conf_hit_events.ge(confirmation_min_events)
        & result.conf_hit_dates.ge(confirmation_min_dates)
    )
    result["confirmation_absolute_gate"] = (
        result.conf_average_return.gt(0.50)
        & result.conf_win_rate.gt(0.45)
        & result.conf_profit_factor.gt(1.10)
    )
    result["confirmation_matched_gate"] = (
        result.conf_strict_effect.gt(0.20)
        & result.conf_strict_lower.gt(0)
        & result.conf_p_holm.lt(0.05)
    )
    result["confirmation_year_gate"] = (
        result.conf_positive_years.ge(5) & result.conf_total_years.ge(6)
    )
    result["confirmation_drop_best_gate"] = result.conf_drop_best_effect.gt(0)
    result["confirmation_block40_gate"] = result.conf_block40_lower.ge(-0.10)
    result["confirmation_incremental_gate"] = (
        result.conf_incremental_effect.gt(0)
        & result.conf_incremental_lower.gt(0)
    )
    confirmation_gates = [
        "confirmation_sample_gate", "confirmation_absolute_gate",
        "confirmation_matched_gate", "confirmation_year_gate",
        "confirmation_drop_best_gate", "confirmation_block40_gate",
        "confirmation_incremental_gate",
    ]
    result["confirmation_pass"] = result[confirmation_gates].all(axis=1)
    result["classification"] = np.select(
        [result.discovery_pass & result.confirmation_pass, result.discovery_pass],
        ["transfer_selected", "confirmation_rejected"],
        default="discovery_rejected",
    )
    return result, pd.DataFrame(daily_rows), pd.DataFrame(yearly_rows)


def audit_transfer_outputs(
    cards: pd.DataFrame,
    events: pd.DataFrame,
    *,
    candidate_ids: tuple[str, ...] = CANDIDATE_IDS,
) -> dict[str, object]:
    keys = ["candidate_id", "ts_code", "signal_date"]
    duplicates = int(events[keys].duplicated().sum())
    candidates = set(cards.candidate_id)
    selected = cards.loc[
        cards.classification.eq("transfer_selected"), "candidate_id"
    ].tolist()
    passed = (
        candidates == set(candidate_ids)
        and len(cards) == len(candidate_ids)
        and duplicates == 0
        and set(events.candidate_id).issubset(set(candidate_ids))
    )
    return {
        "passed": bool(passed),
        "candidate_count": int(len(cards)),
        "expanded_event_rows": int(len(events)),
        "duplicate_events": duplicates,
        "selected_candidates": selected,
    }


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_parquet(frame: pd.DataFrame, path: Path) -> None:
    temporary = path.with_suffix(".partial.parquet")
    frame.to_parquet(temporary, index=False, compression="zstd")
    temporary.replace(path)


def run_study(config: StudyConfig) -> dict[str, object]:
    d7 = json.loads(config.d7_manifest.read_text(encoding="utf-8"))
    if d7.get("status") != "complete" or not d7.get("audit", {}).get("passed"):
        raise ValueError("D7 manifest must be complete and audited")
    d7_cache = Path(d7["cache"])
    signature_inputs = {
        "d7": d7["signature"],
        "code": _file_hash(Path(__file__)),
        "bootstrap_samples": config.bootstrap_samples,
        "seed": config.seed,
    }
    signature = hashlib.sha256(
        json.dumps(signature_inputs, sort_keys=True).encode()
    ).hexdigest()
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
        "inputs": signature_inputs,
        "hypothesis_family": {
            "signals": list(SIGNAL_IDS),
            "factors": list(FACTOR_IDS),
            "candidates": list(CANDIDATE_IDS),
            "threshold": "single component percentile >= 0.80",
            "threshold_search": False,
        },
        "evidence_status": (
            "retrospective walk-forward; historical periods have been examined"
        ),
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    scored = load_scored_events(d7_cache)
    expanded = expand_transfer_candidates(scored)
    repository = QuantRepository(config.database, read_only=True)
    try:
        calendar = pd.DatetimeIndex(
            repository.load_trade_dates(
                pd.Timestamp("2016-01-01").date(),
                pd.Timestamp("2026-08-27").date(),
            )
        )
    finally:
        repository.close()
    cards, daily, yearly = analyze_transfer_matrix(
        expanded,
        calendar=calendar,
        samples=config.bootstrap_samples,
        seed=config.seed,
    )
    event_columns = [
        "candidate_id", "signal_id", "factor_id", "ts_code", "signal_date",
        "entry_date", "exit_date", "status", "slot_return", "strict_excess",
        "factor_score", "factor_hit", "period",
    ]
    event_columns = [column for column in event_columns if column in expanded.columns]
    stored_events = expanded.loc[:, event_columns]
    cards.to_csv(config.output / "candidate_cards.csv", index=False)
    daily.to_csv(config.output / "daily.csv", index=False)
    yearly.to_csv(config.output / "yearly.csv", index=False)
    _atomic_parquet(stored_events, config.output / "events.parquet")
    audit = audit_transfer_outputs(cards, stored_events)
    (config.output / "audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if not audit["passed"]:
        raise AssertionError("D8 output audit failed")
    manifest.update(
        {
            "status": "complete",
            "audit": audit,
            "selected_candidates": audit["selected_candidates"],
            "portfolio_status": (
                "pending_transfer_gate_passed"
                if audit["selected_candidates"]
                else "not_run_transfer_gate_failed"
            ),
        }
    )
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {"stage": "complete", "selected": audit["selected_candidates"]},
            ensure_ascii=False,
        ),
        flush=True,
    )
    return {
        "cards": cards,
        "daily": daily,
        "yearly": yearly,
        "audit": audit,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--d7-manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--bootstrap-samples", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=7)
    values = parser.parse_args()
    run_study(
        StudyConfig(
            database=values.db,
            d7_manifest=values.d7_manifest,
            output=values.output,
            bootstrap_samples=values.bootstrap_samples,
            seed=values.seed,
        )
    )


if __name__ == "__main__":
    main()
