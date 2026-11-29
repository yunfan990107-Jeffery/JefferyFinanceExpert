"""Orchestration and per-year statistics for the D6 factor census."""
from __future__ import annotations

import argparse
from collections.abc import Iterable
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from core.quant.research.factor_census_catalog import CensusFactor, FACTORS
from core.quant.research.factor_census_statistics import (
    benjamini_hochberg,
    daily_quantile_spread,
    daily_rank_ic,
    freeze_direction,
)
from core.quant.research.calendar_statistics import calendar_bootstrap, holm_adjust
from core.quant.data.repository import QuantRepository
from core.quant.research.factor_census_panel import build_year_panel


STUDY_VERSION = "factor-census.d6.v1"


@dataclass(frozen=True)
class StudyConfig:
    database: Path
    d0_manifest: Path
    b1_cache: Path
    brick_cache: Path
    output: Path
    cache_dir: Path
    batch_size: int = 250
    bootstrap_samples: int = 1000
    seed: int = 7


def factor_target(factor: CensusFactor) -> tuple[str, tuple[str, ...]]:
    if factor.kind == "industry":
        return "market_excess", ()
    return "industry_excess", ("industry",)


def _daily_rows(
    factor: CensusFactor,
    values: pd.Series,
    *,
    metric: str,
    target: str,
) -> list[dict[str, object]]:
    return [
        {
            "factor_id": factor.factor_id,
            "kind": factor.kind,
            "trade_date": pd.Timestamp(when),
            "metric": metric,
            "value": float(value),
            "target": target,
        }
        for when, value in values.items()
        if np.isfinite(value)
    ]


def year_factor_metrics(
    panel: pd.DataFrame,
    *,
    factors: Iterable[CensusFactor] = FACTORS,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    required = {
        "trade_date", "industry", "slot_return", "market_excess",
        "industry_excess", "strict_excess",
    }
    missing = required.difference(panel.columns)
    if missing:
        raise ValueError(f"missing census panel columns: {sorted(missing)}")
    frame = panel.copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    rows: list[dict[str, object]] = []
    coverage_rows: list[dict[str, object]] = []
    total = len(frame)
    for factor in factors:
        if factor.factor_id not in frame:
            finite = pd.Series(False, index=frame.index)
        else:
            finite = pd.to_numeric(frame[factor.factor_id], errors="coerce").replace(
                [np.inf, -np.inf], np.nan
            ).notna()
        target, neutral_groups = factor_target(factor)
        coverage_rows.append(
            {
                "factor_id": factor.factor_id,
                "kind": factor.kind,
                "observations": int(finite.sum()),
                "total_rows": int(total),
                "coverage": float(finite.mean()) if total else 0.0,
                "dates": int(frame.loc[finite, "trade_date"].nunique()),
                "minimum_coverage": factor.minimum_coverage,
            }
        )
        if not finite.any():
            continue
        selected = frame.loc[finite]
        ic = daily_rank_ic(selected, factor=factor.factor_id, target=target)
        rows.extend(_daily_rows(factor, ic, metric="rank_ic", target=target))
        for metric, outcome in (
            ("main_spread", target),
            ("raw_spread", "slot_return"),
        ):
            spread = daily_quantile_spread(
                selected,
                factor=factor.factor_id,
                target=outcome,
                neutral_groups=neutral_groups,
            )
            rows.extend(_daily_rows(factor, spread, metric=metric, target=outcome))
        if factor.kind != "industry":
            strict = daily_quantile_spread(
                selected,
                factor=factor.factor_id,
                target="strict_excess",
                neutral_groups=neutral_groups,
            )
            rows.extend(
                _daily_rows(
                    factor,
                    strict,
                    metric="strict_spread",
                    target="strict_excess",
                )
            )
    daily = pd.DataFrame(
        rows,
        columns=["factor_id", "kind", "trade_date", "metric", "value", "target"],
    )
    return daily, pd.DataFrame(coverage_rows)


def apply_discovery_fdr(cards: pd.DataFrame) -> pd.DataFrame:
    required = {"factor_id", "eligible_for_test", "p_value"}
    missing = required.difference(cards.columns)
    if missing:
        raise ValueError(f"missing FDR columns: {sorted(missing)}")
    result = cards.copy()
    result["q_value"] = np.nan
    eligible = result["eligible_for_test"].fillna(False).astype(bool)
    result.loc[eligible, "q_value"] = benjamini_hochberg(
        pd.to_numeric(result.loc[eligible, "p_value"], errors="coerce").to_numpy()
    )
    return result


def _metric_series(daily: pd.DataFrame, factor_id: str, metric: str) -> pd.Series:
    selected = daily.loc[
        daily.factor_id.eq(factor_id) & daily.metric.eq(metric),
        ["trade_date", "value"],
    ].copy()
    selected["trade_date"] = pd.to_datetime(selected["trade_date"])
    selected["value"] = pd.to_numeric(selected["value"], errors="coerce")
    return selected.dropna().set_index("trade_date")["value"].sort_index()


def _period(series: pd.Series, start_year: int, end_year: int) -> pd.Series:
    years = pd.DatetimeIndex(series.index).year
    return series.loc[(years >= start_year) & (years <= end_year)]


def _coverage_summary(coverage: pd.DataFrame, factor_id: str, start: int, end: int) -> dict[str, float | int]:
    selected = coverage.loc[
        coverage.factor_id.eq(factor_id)
        & coverage.year.between(start, end)
    ]
    observations = int(selected.observations.sum())
    total = int(selected.total_rows.sum())
    return {
        "observations": observations,
        "total_rows": total,
        "coverage": observations / total if total else 0.0,
        "dates": int(selected.dates.sum()),
    }


def build_candidate_cards(
    daily: pd.DataFrame,
    coverage: pd.DataFrame,
    *,
    calendar: pd.DatetimeIndex,
    factors: Iterable[CensusFactor] = FACTORS,
    samples: int = 1000,
    seed: int = 7,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Apply the preregistered discovery and confirmation gates."""
    factor_list = tuple(factors)
    rows: list[dict[str, object]] = []
    bootstrap_rows: list[dict[str, object]] = []
    discovery_calendar = calendar[(calendar.year >= 2016) & (calendar.year <= 2020)]
    confirmation_calendar = calendar[(calendar.year >= 2021) & (calendar.year <= 2026)]
    for factor in factor_list:
        main = _metric_series(daily, factor.factor_id, "main_spread")
        strict = _metric_series(daily, factor.factor_id, "strict_spread")
        ic = _metric_series(daily, factor.factor_id, "rank_ic")
        discovery = _period(main, 2016, 2020)
        validation = _period(main, 2021, 2023)
        retrospective = _period(main, 2024, 2026)
        discovery_ic = _period(ic, 2016, 2020)
        discovery_coverage = _coverage_summary(coverage, factor.factor_id, 2016, 2020)
        confirmation_coverage = _coverage_summary(coverage, factor.factor_id, 2021, 2026)
        discovery_boot = calendar_bootstrap(
            discovery,
            discovery_calendar,
            samples=samples,
            seed=seed,
            block_length=20,
        )
        bootstrap_rows.append(
            {"factor_id": factor.factor_id, "period": "discovery", "metric": "main_spread", **discovery_boot}
        )
        discovery_effect = discovery_boot["estimate"]
        direction = (
            freeze_direction(float(discovery_effect))
            if discovery_effect is not None and np.isfinite(discovery_effect) and discovery_effect != 0
            else 0
        )
        discovery_yearly = discovery.groupby(discovery.index.year).mean() * direction
        eligible = (
            discovery_coverage["coverage"] >= factor.minimum_coverage
            and discovery_coverage["dates"] >= 30
            and discovery_coverage["observations"] >= 1000
            and discovery_boot["p_centered"] is not None
        )
        rows.append(
            {
                "factor_id": factor.factor_id,
                "kind": factor.kind,
                "family": factor.family,
                "minimum_coverage": factor.minimum_coverage,
                "discovery_coverage": discovery_coverage["coverage"],
                "discovery_observations": discovery_coverage["observations"],
                "discovery_dates": discovery_coverage["dates"],
                "discovery_effect": discovery_effect,
                "direction": direction,
                "discovery_rank_ic": float(discovery_ic.mean()) if len(discovery_ic) else np.nan,
                "discovery_positive_years": int(discovery_yearly.gt(0).sum()),
                "discovery_total_years": int(len(discovery_yearly)),
                "eligible_for_test": bool(eligible),
                "p_value": discovery_boot["p_centered"],
                "confirmation_observations": confirmation_coverage["observations"],
                "confirmation_dates": confirmation_coverage["dates"],
                "_validation_effect": float(validation.mean() * direction) if len(validation) else np.nan,
                "_retrospective_effect": float(retrospective.mean() * direction) if len(retrospective) else np.nan,
            }
        )
    cards = apply_discovery_fdr(pd.DataFrame(rows))
    cards["coverage_gate"] = cards.discovery_coverage.ge(cards.minimum_coverage)
    cards["ic_gate"] = cards.discovery_rank_ic.abs().ge(0.01)
    cards["effect_gate"] = (cards.discovery_effect * cards.direction).gt(0)
    cards["fdr_gate"] = cards.q_value.le(0.10)
    cards["discovery_year_gate"] = (
        cards.discovery_positive_years.ge(4) & cards.discovery_total_years.ge(5)
    )
    cards["all_discovery_gates"] = cards[
        ["eligible_for_test", "coverage_gate", "ic_gate", "effect_gate", "fdr_gate", "discovery_year_gate"]
    ].all(axis=1)

    confirmation_p: list[float] = []
    candidate_indices = cards.index[cards.all_discovery_gates].tolist()
    confirmation_details: dict[int, dict[str, object]] = {}
    for index in candidate_indices:
        row = cards.loc[index]
        factor_id = str(row.factor_id)
        direction = int(row.direction)
        main = _metric_series(daily, factor_id, "main_spread") * direction
        strict = _metric_series(daily, factor_id, "strict_spread") * direction
        confirmation = _period(main, 2021, 2026)
        validation = _period(main, 2021, 2023)
        retrospective = _period(main, 2024, 2026)
        annual = confirmation.groupby(confirmation.index.year).mean()
        primary = calendar_bootstrap(
            confirmation,
            confirmation_calendar,
            samples=samples,
            seed=seed,
            block_length=20,
        )
        sensitivity = calendar_bootstrap(
            confirmation,
            confirmation_calendar,
            samples=samples,
            seed=seed,
            block_length=40,
        )
        strict_primary = (
            calendar_bootstrap(
                _period(strict, 2021, 2026),
                confirmation_calendar,
                samples=samples,
                seed=seed,
                block_length=20,
            )
            if len(strict)
            else {"estimate": None, "lower": None, "upper": None, "p_centered": None}
        )
        for metric, result in (
            ("main_spread", primary),
            ("main_spread_block40", sensitivity),
            ("strict_spread", strict_primary),
        ):
            bootstrap_rows.append(
                {"factor_id": factor_id, "period": "confirmation", "metric": metric, **result}
            )
        drop_best = (
            float((annual.sum() - annual.max()) / (len(annual) - 1))
            if len(annual) > 1
            else np.nan
        )
        confirmation_p.append(
            float(primary["p_centered"]) if primary["p_centered"] is not None else np.nan
        )
        confirmation_details[index] = {
            "validation_effect": float(validation.mean()) if len(validation) else np.nan,
            "retrospective_effect": float(retrospective.mean()) if len(retrospective) else np.nan,
            "confirmation_effect": primary["estimate"],
            "confirmation_lower": primary["lower"],
            "confirmation_upper": primary["upper"],
            "confirmation_p": primary["p_centered"],
            "confirmation_positive_years": int(annual.gt(0).sum()),
            "confirmation_total_years": int(len(annual)),
            "drop_best_effect": drop_best,
            "block40_lower": sensitivity["lower"],
            "strict_effect": strict_primary["estimate"],
            "strict_lower": strict_primary["lower"],
            "strict_upper": strict_primary["upper"],
        }
    adjusted = holm_adjust(confirmation_p) if confirmation_p else []
    for index, p_holm in zip(candidate_indices, adjusted):
        confirmation_details[index]["confirmation_p_holm"] = p_holm

    detail_columns = [
        "validation_effect", "retrospective_effect", "confirmation_effect",
        "confirmation_lower", "confirmation_upper", "confirmation_p",
        "confirmation_p_holm", "confirmation_positive_years",
        "confirmation_total_years", "drop_best_effect", "block40_lower",
        "strict_effect", "strict_lower", "strict_upper",
    ]
    for column in detail_columns:
        cards[column] = np.nan
    for index, details in confirmation_details.items():
        for column, value in details.items():
            cards.loc[index, column] = value

    cards["validation_gate"] = cards.validation_effect.gt(0)
    cards["retrospective_gate"] = cards.retrospective_effect.gt(0)
    cards["interval_gate"] = cards.confirmation_lower.gt(0)
    cards["holm_gate"] = cards.confirmation_p_holm.lt(0.05)
    cards["confirmation_year_gate"] = (
        cards.confirmation_positive_years.ge(5) & cards.confirmation_total_years.ge(6)
    )
    cards["drop_best_gate"] = cards.drop_best_effect.gt(0)
    cards["block40_gate"] = cards.block40_lower.ge(-0.10)
    strict_gate = cards.strict_effect.gt(0)
    style = cards.kind.eq("style")
    strict_gate.loc[style] = cards.loc[style, "strict_upper"].ge(0)
    industry = cards.kind.eq("industry")
    strict_gate.loc[industry] = True
    cards["strict_gate"] = strict_gate.fillna(False)
    cards["sample_gate"] = (
        cards.confirmation_observations.ge(1000) & cards.confirmation_dates.ge(30)
    )
    confirmation_gates = [
        "validation_gate", "retrospective_gate", "interval_gate", "holm_gate",
        "confirmation_year_gate", "drop_best_gate", "block40_gate", "strict_gate",
        "sample_gate",
    ]
    cards["all_confirmation_gates"] = cards[confirmation_gates].all(axis=1)
    cards["classification"] = np.select(
        [
            cards.all_discovery_gates & cards.all_confirmation_gates,
            cards.all_discovery_gates,
            cards.eligible_for_test,
        ],
        ["confirmed", "confirmation_rejected", "discovery_rejected"],
        default="ineligible",
    )
    cards = cards.drop(columns=["_validation_effect", "_retrospective_effect"])
    return cards, pd.DataFrame(bootstrap_rows)


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _code_hash() -> str:
    digest = hashlib.sha256(STUDY_VERSION.encode())
    root = Path(__file__).resolve().parent
    for name in (
        "factor_census_catalog.py",
        "factor_census_panel.py",
        "factor_census_statistics.py",
        "factor_census_study.py",
    ):
        digest.update((root / name).read_bytes())
    return digest.hexdigest()


def _cache_signature(
    config: StudyConfig,
    d0: dict,
    *,
    context_signature: str,
    input_hashes: dict[str, str],
) -> str:
    payload = {
        "version": STUDY_VERSION,
        "d0_signature": d0["signature"],
        "context_signature": context_signature,
        "input_hashes": input_hashes,
        "code_hash": _code_hash(),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _atomic_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".partial.parquet")
    frame.to_parquet(temporary, index=False, compression="zstd")
    temporary.replace(path)


def _write_csv(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(path, index=False)


def _context_signature(repository: QuantRepository) -> str:
    row = repository.connection.execute(
        """
        SELECT data_signature, count(*)
        FROM industry_state_daily
        WHERE feature_version='industry.sw_l1.v1'
        GROUP BY data_signature
        ORDER BY count(*) DESC
        LIMIT 1
        """
    ).fetchone()
    if not row or not row[0]:
        raise ValueError("missing frozen industry context signature")
    return str(row[0])


def _yearly_table(daily: pd.DataFrame, cards: pd.DataFrame) -> pd.DataFrame:
    yearly = (
        daily.groupby(
            ["factor_id", "kind", daily.trade_date.dt.year.rename("year"), "metric", "target"],
            observed=True,
        )["value"]
        .agg(estimate="mean", observed_dates="size")
        .reset_index()
    )
    directions = cards.set_index("factor_id")["direction"]
    yearly["direction"] = yearly.factor_id.map(directions).fillna(0).astype(int)
    yearly["oriented_estimate"] = yearly.estimate * yearly.direction
    return yearly


def _manifest_config(config: StudyConfig) -> dict[str, object]:
    return {
        key: str(value) if isinstance(value, Path) else value
        for key, value in asdict(config).items()
    }


def run_study(config: StudyConfig) -> dict[str, object]:
    d0 = json.loads(config.d0_manifest.read_text(encoding="utf-8"))
    if d0.get("status") != "complete":
        raise ValueError("D0 manifest must be complete")
    label_glob = Path(d0["cache"]) / "batch-*.parquet"
    input_hashes = {
        "b1_v3": _file_hash(config.b1_cache),
        "brick": _file_hash(config.brick_cache),
    }
    repository = QuantRepository(config.database, read_only=True)
    try:
        context_signature = _context_signature(repository)
        signature = _cache_signature(
            config,
            d0,
            context_signature=context_signature,
            input_hashes=input_hashes,
        )
        cache = config.cache_dir / signature[:20]
        cache.mkdir(parents=True, exist_ok=True)
        config.output.mkdir(parents=True, exist_ok=True)
        manifest_path = config.output / "manifest.json"
        manifest: dict[str, object] = {
            "version": STUDY_VERSION,
            "status": "running",
            "signature": signature,
            "config": _manifest_config(config),
            "d0_signature": d0["signature"],
            "label_glob": str(label_glob),
            "context_signature": context_signature,
            "input_hashes": input_hashes,
            "code_hash": _code_hash(),
            "cache": str(cache.resolve()),
            "evidence_status": "retrospective walk-forward; historical periods have been examined",
        }
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        calendar = pd.DatetimeIndex(
            repository.load_trade_dates(
                pd.Timestamp("2016-01-01").date(),
                pd.Timestamp("2026-08-27").date(),
            )
        )
        daily_frames: list[pd.DataFrame] = []
        coverage_frames: list[pd.DataFrame] = []
        panel_counts: dict[str, int] = {}
        for year in range(2016, 2027):
            panel_path = cache / f"panel-{year}.parquet"
            daily_path = cache / f"daily-{year}.parquet"
            coverage_path = cache / f"coverage-{year}.parquet"
            if not panel_path.exists():
                panel = build_year_panel(
                    repository,
                    label_glob=label_glob,
                    year=year,
                    b1_path=config.b1_cache,
                    brick_path=config.brick_cache,
                    batch_size=config.batch_size,
                )
                _atomic_parquet(panel, panel_path)
            else:
                panel = pd.read_parquet(panel_path)
            panel_counts[str(year)] = int(len(panel))
            if not daily_path.exists() or not coverage_path.exists():
                daily_year, coverage_year = year_factor_metrics(panel)
                coverage_year["year"] = year
                _atomic_parquet(daily_year, daily_path)
                _atomic_parquet(coverage_year, coverage_path)
            else:
                daily_year = pd.read_parquet(daily_path)
                coverage_year = pd.read_parquet(coverage_path)
            daily_frames.append(daily_year)
            coverage_frames.append(coverage_year)
            print(
                json.dumps(
                    {
                        "stage": "year",
                        "year": year,
                        "panel_rows": len(panel),
                        "daily_rows": len(daily_year),
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
            del panel
        daily = pd.concat(daily_frames, ignore_index=True)
        daily["trade_date"] = pd.to_datetime(daily["trade_date"])
        coverage = pd.concat(coverage_frames, ignore_index=True)
        cards, bootstraps = build_candidate_cards(
            daily,
            coverage,
            calendar=calendar,
            samples=config.bootstrap_samples,
            seed=config.seed,
        )
        yearly = _yearly_table(daily, cards)
        _atomic_parquet(daily, config.output / "daily_metrics.parquet")
        _write_csv(coverage, config.output / "coverage.csv")
        _write_csv(cards, config.output / "factor_cards.csv")
        _write_csv(bootstraps, config.output / "bootstrap.csv")
        _write_csv(yearly, config.output / "yearly.csv")

        factor_ids = {factor.factor_id for factor in FACTORS}
        duplicates = int(
            daily[["factor_id", "trade_date", "metric"]].duplicated().sum()
        )
        coverage_years = coverage.groupby("factor_id").year.nunique().to_dict()
        audit = {
            "passed": bool(
                set(cards.factor_id) == factor_ids
                and duplicates == 0
                and all(coverage_years.get(factor_id) == 11 for factor_id in factor_ids)
            ),
            "factor_count": len(factor_ids),
            "card_count": int(len(cards)),
            "daily_rows": int(len(daily)),
            "duplicate_daily_metrics": duplicates,
            "panel_rows": panel_counts,
            "confirmed_factors": cards.loc[
                cards.classification.eq("confirmed"), "factor_id"
            ].tolist(),
        }
        (config.output / "audit.json").write_text(
            json.dumps(audit, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if not audit["passed"]:
            raise AssertionError("D6 output audit failed")
        manifest.update(
            {
                "status": "complete",
                "audit": audit,
                "confirmed_factors": audit["confirmed_factors"],
                "next_stage": (
                    "d7_factor_combination"
                    if audit["confirmed_factors"]
                    else "expand_data_or_new_factor_family"
                ),
            }
        )
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(
            json.dumps(
                {"stage": "complete", "confirmed": audit["confirmed_factors"]},
                ensure_ascii=False,
            ),
            flush=True,
        )
        return {
            "cards": cards,
            "coverage": coverage,
            "bootstraps": bootstraps,
            "yearly": yearly,
            "audit": audit,
        }
    finally:
        repository.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--d0-manifest", required=True, type=Path)
    parser.add_argument("--b1-cache", required=True, type=Path)
    parser.add_argument("--brick-cache", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cache-dir", required=True, type=Path)
    parser.add_argument("--batch-size", type=int, default=250)
    parser.add_argument("--bootstrap-samples", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=7)
    values = parser.parse_args()
    run_study(
        StudyConfig(
            values.db,
            values.d0_manifest,
            values.b1_cache,
            values.brick_cache,
            values.output,
            values.cache_dir,
            values.batch_size,
            values.bootstrap_samples,
            values.seed,
        )
    )


if __name__ == "__main__":
    main()
