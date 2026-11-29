"""Point-in-time input panels for frozen Strategy One forward tracking.

The historical D6 factor-census panels stop at the research cutoff and are
derived from outcome labels. Forward dates need an independent cross-section;
only columns read by ``build_cash_value_events`` are materialized here.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from datetime import date, timedelta
from pathlib import Path

import duckdb
import pandas as pd

from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository
from core.quant.research.cash_breadth_reversal_backtest import build_candidate_frame
from core.quant.research.strategy_one_d21 import _d21_warmup_start
from core.quant.research.strategy_one_d23 import strategy_for_d23_variant
from core.quant.strategy.evaluator import build_signal_frame


PARITY_COLUMNS = (
    "raw_hit", "technical_score", "factor_score", "cash_hit",
    "above_ma20_ratio", "above_ma20_ratio_lag5", "above_ma60_ratio",
    "low_breadth_hit", "breadth_rebound_hit",
)


def merge_candidate_repair_window(
    frozen: pd.DataFrame,
    repaired: pd.DataFrame,
    start: date,
    end: date,
) -> pd.DataFrame:
    """Replace one closed historical window without duplicating stock-days."""
    if start > end:
        raise ValueError("candidate repair start must not exceed end")
    keys = ["ts_code", "trade_date"]
    for name, frame in (("frozen", frozen), ("repaired", repaired)):
        missing = set(keys).difference(frame.columns)
        if missing:
            raise ValueError(f"{name} candidates missing columns: {sorted(missing)}")
        if frame[keys].duplicated().any():
            raise ValueError(f"duplicate {name} candidate stock-day keys")

    frozen_dates = pd.to_datetime(frozen.trade_date).dt.date
    repaired_dates = pd.to_datetime(repaired.trade_date).dt.date
    prefix_and_suffix = frozen.loc[~frozen_dates.between(start, end)].copy()
    replacement = repaired.loc[repaired_dates.between(start, end)].copy()
    merged = pd.concat([prefix_and_suffix, replacement], ignore_index=True)
    merged["trade_date"] = pd.to_datetime(merged.trade_date).dt.date
    if merged[keys].duplicated().any():
        raise ValueError("duplicate merged candidate stock-day keys")
    return merged


def build_forward_cash_panels(
    repository: QuantRepository,
    start: date,
    end: date,
    output: Path,
) -> dict[int, Path]:
    """Write mainboard stock-day panels with historical industry membership.

    ``strict_excess`` is deliberately null: it is a label-derived research
    outcome, not an input to the cash/value percentile and unavailable live.
    """
    if start > end:
        raise ValueError("forward panel start must not exceed end")
    bars = repository.load_standard_bars(
        start, end, repository.mainboard_security_codes()
    )
    if bars.empty:
        raise ValueError("no mainboard bars in forward panel window")
    # D0's historical census labels include only stock-days eligible for an
    # entry. Reusing all raw bars would inflate the industry denominator and
    # silently change the frozen 80th-percentile cash/value gate.
    close = pd.to_numeric(bars.continuous_close, errors="coerce")
    eligible = (
        bars.is_entry_eligible.fillna(False).astype(bool)
        & bars.is_tradable.fillna(False).astype(bool)
        & close.gt(0)
    )
    keys = bars.loc[eligible, ["ts_code", "trade_date"]].copy()
    if keys.empty:
        raise ValueError("no eligible mainboard stock-days in forward panel window")
    if keys.duplicated().any():
        raise ValueError("duplicate mainboard stock-day bars")

    membership = repository.load_industry_membership(start, end)
    membership = membership[["ts_code", "trade_date", "index_code"]].copy()
    if membership.duplicated(["ts_code", "trade_date"]).any():
        raise ValueError("overlapping historical industry memberships")
    panel = keys.merge(
        membership, on=["ts_code", "trade_date"], how="left",
        validate="one_to_one",
    )
    panel = panel.rename(columns={"index_code": "industry"})
    panel["industry"] = panel["industry"].fillna("")
    panel["strict_excess"] = float("nan")

    output.mkdir(parents=True, exist_ok=True)
    paths: dict[int, Path] = {}
    for year, rows in panel.groupby(pd.to_datetime(panel.trade_date).dt.year):
        target = output / f"panel-{int(year)}.parquet"
        temporary = target.with_suffix(".tmp.parquet")
        rows.to_parquet(temporary, index=False, compression="zstd")
        temporary.replace(target)
        paths[int(year)] = target
    return paths


def assert_candidate_overlap_parity(
    frozen: pd.DataFrame,
    fresh: pd.DataFrame,
) -> int:
    """Reject forward inputs if they cannot reproduce the frozen overlap."""
    keys = ["ts_code", "trade_date"]
    columns = [*keys, *PARITY_COLUMNS]
    if frozen[keys].duplicated().any() or fresh[keys].duplicated().any():
        raise ValueError("duplicate candidate stock-day keys")
    expected = frozen[columns].sort_values(keys).reset_index(drop=True)
    observed = fresh[columns].sort_values(keys).reset_index(drop=True)
    if expected.empty:
        raise ValueError("frozen overlap has no candidate rows")
    expected["trade_date"] = pd.to_datetime(expected.trade_date).dt.date
    observed["trade_date"] = pd.to_datetime(observed.trade_date).dt.date
    # A score on a non-signal stock-day is never used for candidate selection;
    # the archived factor cache can leave it null after a data interruption.
    for frame in (expected, observed):
        frame.loc[~frame.raw_hit.fillna(False).astype(bool), "technical_score"] = float("nan")
        for column in (
            "raw_hit", "cash_hit", "low_breadth_hit", "breadth_rebound_hit"
        ):
            frame[column] = frame[column].astype("boolean")
    pd.testing.assert_frame_equal(
        observed, expected, check_dtype=False, check_exact=False,
        rtol=1e-10, atol=1e-12,
    )
    return len(expected)


def build_forward_candidates(
    *,
    settings: QuantSettings,
    frozen_manifest: Path,
    start: date,
    end: date,
    output: Path,
) -> dict[str, object]:
    """Extend D23 candidate inputs only after a historical overlap parity check.

    ``start`` is the first unseen date. The frozen cache is never rewritten.
    This only prepares signals; portfolio results require a separate run with
    corporate actions and actual next-open execution.
    """
    manifest = json.loads(frozen_manifest.read_text(encoding="utf-8"))
    if manifest.get("audit", {}).get("decisions", {}).get("official_strategy") != "recent_cohort_any_loss_cap5":
        raise ValueError("manifest is not the frozen D23 strategy")
    cutoff = date.fromisoformat(manifest["period"]["end"])
    if start <= cutoff or start > end:
        raise ValueError("forward range must begin after the frozen cutoff")
    cache_name = Path(manifest["inputs"]["candidate_cache"]).name
    frozen_cache = settings.db_path.parent / "research_cache" / "cash-breadth-reversal" / cache_name
    frozen_hash = hashlib.sha256(frozen_cache.read_bytes()).hexdigest()
    if frozen_hash != manifest["inputs"]["candidate_cache_sha256"]:
        raise ValueError("frozen candidate cache hash mismatch")
    quant_root = Path(__file__).resolve().parents[1]
    for relative, expected_hash in manifest["inputs"]["runtime_code_files"].items():
        actual_hash = hashlib.sha256((quant_root / relative).read_bytes()).hexdigest()
        if actual_hash != expected_hash:
            raise ValueError(f"frozen D23 runtime code drift: {relative}")

    parquet_path = Path(os.path.relpath(frozen_cache.resolve(), Path.cwd())).as_posix()
    connection = duckdb.connect()
    try:
        cash_scored_through = connection.execute(
            "SELECT MAX(trade_date) FROM read_parquet(?) "
            "WHERE trade_date <= ? AND factor_score IS NOT NULL",
            [parquet_path, cutoff],
        ).fetchone()[0]
    finally:
        connection.close()
    if cash_scored_through is None:
        raise ValueError("frozen candidate cache has no cash-value scores")

    repository = QuantRepository(settings.db_path, read_only=True)
    try:
        if repository.data_version() < end.strftime("%Y%m%d"):
            raise ValueError("daily bars do not reach forward end")
        data_version = repository.data_version()
        mainboard_codes = repository.mainboard_security_codes()
        prior_dates = repository.load_trade_dates(
            cash_scored_through - timedelta(days=90), cash_scored_through
        )
        if len(prior_dates) < 12:
            raise ValueError("at least twelve pre-cutoff sessions are required")
        overlap_start = prior_dates[-12]
        comparable_start = prior_dates[-7]
        output.mkdir(parents=True, exist_ok=True)
        panel_dir = output / "cash_panels"
        build_forward_cash_panels(repository, overlap_start, end, panel_dir)

        spec = strategy_for_d23_variant("recent_cohort_any_loss_cap5")
        # Preserve the original factor-series origin. Recomputing rolling MA5
        # from a short slice can flip exact-MA ties at floating-point precision.
        frozen_start = date.fromisoformat(manifest["period"]["start"])
        warmup = _d21_warmup_start(repository, spec, frozen_start)
        bars = repository.load_standard_bars(warmup, end, mainboard_codes)
        signal_frame = build_signal_frame(
            spec, bars, cache_dir=settings.db_path.parent / "factor_cache"
        )
        fresh = build_candidate_frame(
            repository, settings.db_path, signal_frame,
            panel_dir, overlap_start, end,
        )
    finally:
        repository.close()

    connection = duckdb.connect()
    try:
        # DuckDB's Windows Parquet glob cannot reliably open a Unicode absolute
        # path, whereas the cwd-relative ASCII path points to the same file.
        frozen = connection.execute(
            "SELECT * FROM read_parquet(?) WHERE trade_date BETWEEN ? AND ?",
            [parquet_path, comparable_start, cash_scored_through],
        ).df()
    finally:
        connection.close()
    frozen = frozen.loc[frozen.ts_code.isin(mainboard_codes)].copy()
    recent = fresh.loc[
        pd.to_datetime(fresh.trade_date).dt.date.between(
            comparable_start, cash_scored_through
        )
    ]
    # Keep failed audits inspectable; these are diagnostic inputs, never
    # approved forward candidates.
    frozen.to_parquet(output / "overlap-frozen.parquet", index=False)
    recent.to_parquet(output / "overlap-fresh.parquet", index=False)
    parity_rows = assert_candidate_overlap_parity(frozen, recent)
    dated = pd.to_datetime(fresh.trade_date).dt.date
    extended = fresh.loc[
        dated.gt(cash_scored_through) & dated.le(end)
    ].copy()
    target = output / "candidates.parquet"
    temporary = target.with_suffix(".tmp.parquet")
    extended.to_parquet(temporary, index=False, compression="zstd")
    temporary.replace(target)
    repair_mask = dated.gt(cash_scored_through) & dated.lt(start)
    prospective_mask = dated.between(start, end)
    raw_hit = extended.raw_hit.fillna(False).astype(bool)
    cash_hit = extended.cash_hit.fillna(False).astype(bool)
    extended_dates = pd.to_datetime(extended.trade_date).dt.date
    extended_repair = extended_dates.gt(cash_scored_through) & extended_dates.lt(start)
    extended_prospective = extended_dates.between(start, end)
    audit = {
        "status": "candidates_only",
        "frozen_manifest_sha256": hashlib.sha256(frozen_manifest.read_bytes()).hexdigest(),
        "frozen_candidate_sha256": frozen_hash,
        "data_version": data_version,
        "frozen_cash_scored_through": cash_scored_through.isoformat(),
        "start": start.isoformat(),
        "end": end.isoformat(),
        "overlap_parity_rows": parity_rows,
        "historical_repair_rows": int(repair_mask.sum()),
        "prospective_rows": int(prospective_mask.sum()),
        "historical_repair_raw_signal_rows": int((raw_hit & extended_repair).sum()),
        "prospective_raw_signal_rows": int((raw_hit & extended_prospective).sum()),
        "historical_repair_cash_signal_rows": int((raw_hit & cash_hit & extended_repair).sum()),
        "prospective_cash_signal_rows": int((raw_hit & cash_hit & extended_prospective).sum()),
    }
    (output / "audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    return audit


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--frozen-manifest", type=Path,
        default=Path("research/backtests/2026-09-22-d23-recent-cohort-risk/manifest.json"),
    )
    args = parser.parse_args()
    audit = build_forward_candidates(
        settings=QuantSettings.from_env(),
        frozen_manifest=args.frozen_manifest,
        start=args.start,
        end=args.end,
        output=args.output,
    )
    print(json.dumps(audit, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
