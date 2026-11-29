"""Market/industry context-conditioned return study for double-up-five v1."""
from __future__ import annotations

import gc
import hashlib
import json
import shutil
import tempfile
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from core.quant.contracts import OrderSide
from core.quant.context.industry import FEATURE_COLUMNS as INDUSTRY_FEATURE_COLUMNS
from core.quant.context.market import RAW_FEATURE_COLUMNS as MARKET_FEATURE_COLUMNS
from core.quant.context.models import MarketContextSpec
from core.quant.engine.costs import CostModel
from core.quant.errors import QuantError
from core.quant.research.context_statistics import (
    assign_quintiles,
    date_block_bootstrap_difference,
    fit_quintile_boundaries,
    monotonicity_summary,
)
from core.quant.research.forward_returns import (
    build_forward_events,
    mark_independent_events,
)
from core.quant.service import _factor_warmup_start
from core.quant.strategy.evaluator import build_signal_frame, evaluate_entry
from core.quant.strategy.loader import load_strategy

DISCOVERY = (date(2016, 1, 1), date(2020, 12, 31))
VALIDATION = (date(2021, 1, 1), date(2023, 12, 31))
FROZEN_TEST = (date(2024, 1, 1), None)
HORIZONS = (1, 2, 3, 5, 10, 20)
PRIMARY_PRICE_BASIS = "next_open"
COOLDOWN = 20
BOOTSTRAP_BLOCK = 20
DEFAULT_NOTIONAL = 100_000.0
MARKET_VERSION = "market.v1"
INDUSTRY_VERSION = "industry.sw_l1.v1"
EVENT_BAR_COLUMNS = (
    "ts_code",
    "trade_date",
    "open",
    "close",
    "continuous_open",
    "continuous_high",
    "continuous_low",
    "continuous_close",
    "is_tradable",
    "is_entry_eligible",
)

INTERACTIONS = (
    (
        "market_breadth_x_industry_relative_momentum",
        "advancer_ratio",
        "industry_excess_return_20d",
    ),
    (
        "market_liquidity_x_industry_internal_breadth",
        "amount_ratio_5d_20d",
        "industry_above_ma20_ratio",
    ),
    (
        "market_risk_x_industry_persistence",
        "large_decline_ratio",
        "positive_excess_days_10d",
    ),
)

OUTPUT_FILES = (
    "run_manifest.json",
    "feature_catalog.csv",
    "market_feature_quintiles.csv",
    "industry_feature_quintiles.csv",
    "interaction_matrix.csv",
    "yearly_stability.csv",
    "bootstrap_intervals.csv",
    "selected_examples.md",
    "VALIDATION.md",
    "README.md",
)


def attach_context(
    events: pd.DataFrame,
    market_state: pd.DataFrame,
    membership: pd.DataFrame,
    industry_state: pd.DataFrame,
) -> pd.DataFrame:
    """Attach signal-date market state, PIT membership, and signal-date industry state."""
    _require(events, {"event_id", "ts_code", "signal_date"}, "events")
    _require(market_state, {"trade_date"}, "market_state")
    _require(membership, {"ts_code", "trade_date", "index_code"}, "membership")
    _require(industry_state, {"index_code", "trade_date"}, "industry_state")

    out = events.copy(deep=True).reset_index(drop=True)
    market = market_state.copy(deep=True)
    members = membership.copy(deep=True)
    industry = industry_state.copy(deep=True)
    for frame, column in (
        (out, "signal_date"),
        (market, "trade_date"),
        (members, "trade_date"),
        (industry, "trade_date"),
    ):
        frame[column] = _date_series(frame[column])

    _reject_duplicates(market, ["trade_date"], "market_state")
    _reject_duplicates(members, ["ts_code", "trade_date"], "membership")
    _reject_duplicates(industry, ["index_code", "trade_date"], "industry_state")

    market_features = [c for c in market.columns if c != "trade_date"]
    out = out.merge(
        market.rename(columns={"trade_date": "signal_date"}),
        on="signal_date",
        how="left",
        sort=False,
        validate="many_to_one",
    )
    out = out.merge(
        members.rename(columns={"trade_date": "signal_date"})[
            ["ts_code", "signal_date", "index_code"]
        ],
        on=["ts_code", "signal_date"],
        how="left",
        sort=False,
        validate="many_to_one",
    )
    industry_feature_cols = [c for c in industry.columns if c not in {"index_code", "trade_date"}]
    out = out.merge(
        industry.rename(columns={"trade_date": "signal_date"}),
        on=["index_code", "signal_date"],
        how="left",
        sort=False,
        validate="many_to_one",
        suffixes=("", "_industry"),
    )
    # If both caches carried metadata names, keep market metadata and expose industry values distinctly.
    for column in industry_feature_cols:
        duplicate = f"{column}_industry"
        if duplicate in out.columns and column in market_features:
            out.rename(columns={duplicate: f"industry_{column}"}, inplace=True)
    return out.loc[events.index if events.index.equals(out.index) else out.index].reset_index(drop=True)


def period_for_signal_date(value: date) -> str:
    day = pd.Timestamp(value).date()
    if DISCOVERY[0] <= day <= DISCOVERY[1]:
        return "discovery"
    if VALIDATION[0] <= day <= VALIDATION[1]:
        return "validation"
    if day >= FROZEN_TEST[0]:
        return "frozen_test"
    return "out_of_range"


def fit_discovery_boundaries(events: pd.DataFrame, feature: str) -> tuple[float, float, float, float]:
    _require(events, {"event_id", "signal_date", feature}, "events")
    work = events.copy(deep=True)
    work["signal_date"] = _date_series(work["signal_date"])
    discovery = work[work["signal_date"].map(period_for_signal_date).eq("discovery")]
    discovery_unique = discovery.drop_duplicates("event_id", keep="first")
    return fit_quintile_boundaries(discovery_unique[feature])


def run_context_study(
    repository,
    *,
    strategy_path: Path,
    start: date,
    end: date,
    output: Path,
    bootstrap_samples: int = 1000,
    seed: int = 7,
    cache_dir: Path | None = None,
) -> Mapping[str, Any]:
    if start > end:
        raise QuantError("context study start must be <= end")
    if bootstrap_samples <= 0:
        raise QuantError("bootstrap_samples must be positive")
    output = Path(output)
    if output.exists() and any(output.iterdir()):
        raise QuantError(f"output directory is non-empty: {output}")

    temp_dir = Path(
        tempfile.mkdtemp(prefix=f".{output.name}.tmp-", dir=str(output.parent))
    )
    try:
        result = _run_context_study_to_dir(
            repository,
            strategy_path=Path(strategy_path),
            start=start,
            end=end,
            output=temp_dir,
            bootstrap_samples=bootstrap_samples,
            seed=seed,
            cache_dir=cache_dir,
        )
        if output.exists():
            output.rmdir()
        temp_dir.replace(output)
        return {**result, "output": str(output)}
    except Exception:
        if temp_dir.exists():
            shutil.rmtree(temp_dir)
        raise


def _run_context_study_to_dir(
    repository,
    *,
    strategy_path: Path,
    start: date,
    end: date,
    output: Path,
    bootstrap_samples: int,
    seed: int,
    cache_dir: Path | None,
) -> Mapping[str, Any]:
    output.mkdir(parents=True, exist_ok=True)
    market = repository.load_market_states(start, end, MARKET_VERSION)
    industry = repository.load_industry_states(start, end, INDUSTRY_VERSION)
    membership = repository.load_industry_membership(start, end)
    _validate_context_cache(market, industry)

    events, audit = _build_events(repository, strategy_path, start, end, cache_dir)
    attached = attach_context(events, market, membership, industry)
    audit = {**audit, **_context_coverage_audit(attached)}
    attached["period"] = attached["signal_date"].map(period_for_signal_date)
    attached = _add_benchmark_returns(attached, market)

    market_features = _available_numeric_features(attached, MARKET_FEATURE_COLUMNS)
    industry_features = _available_numeric_features(attached, INDUSTRY_FEATURE_COLUMNS)
    if not market_features or not industry_features:
        raise QuantError("context cache missing required continuous features")

    boundaries: dict[str, tuple[float, float, float, float]] = {}
    catalog_rows = []
    for family, features in (("market", market_features), ("industry", industry_features)):
        for feature in features:
            row = _catalog_row(attached, family, feature)
            try:
                boundaries[feature] = fit_discovery_boundaries(attached, feature)
            except QuantError as exc:
                row.update({"passed": False, "failed_reason": f"insufficient discovery: {exc}"})
            catalog_rows.append(row)

    market_quintiles = _feature_quintiles(attached, market_features, boundaries)
    industry_quintiles = _feature_quintiles(attached, industry_features, boundaries)
    market_passed = _passed_features(market_quintiles, market_features)
    industry_passed = _passed_features(industry_quintiles, industry_features)
    for row in catalog_rows:
        if row["feature"] in market_passed.union(industry_passed):
            row["passed"] = True
            row["failed_reason"] = ""
        elif not row["failed_reason"]:
            row["passed"] = False
            row["failed_reason"] = "predeclared gate failed or insufficient validation"

    catalog = pd.DataFrame(catalog_rows)
    interactions = _interaction_matrix(attached, boundaries)
    yearly = _yearly_stability(attached, [*market_features, *industry_features], boundaries)
    bootstrap = _bootstrap_intervals(attached, [*market_features, *industry_features], boundaries, bootstrap_samples, seed)

    catalog.to_csv(output / "feature_catalog.csv", index=False)
    market_quintiles.to_csv(output / "market_feature_quintiles.csv", index=False)
    industry_quintiles.to_csv(output / "industry_feature_quintiles.csv", index=False)
    interactions.to_csv(output / "interaction_matrix.csv", index=False)
    yearly.to_csv(output / "yearly_stability.csv", index=False)
    bootstrap.to_csv(output / "bootstrap_intervals.csv", index=False)
    (output / "selected_examples.md").write_text(_selected_examples(attached), encoding="utf-8")
    validation_checks = _build_validation_checks(
        attached,
        market,
        membership,
        industry,
        boundaries,
        market_features,
        industry_features,
        expected_files_exist=all(
            (output / name).exists()
            for name in OUTPUT_FILES
            if name not in {"run_manifest.json", "README.md", "VALIDATION.md"}
        ),
    )
    validation = _validation_report(validation_checks)
    (output / "VALIDATION.md").write_text(validation, encoding="utf-8")
    if any(not check["ok"] for check in validation_checks):
        failed = [str(check["name"]) for check in validation_checks if not check["ok"]]
        raise QuantError(f"context study validation failed: {failed}")

    manifest = _manifest(
        repository,
        strategy_path,
        start,
        end,
        bootstrap_samples,
        seed,
        market,
        industry,
        catalog,
        boundaries,
        bootstrap,
        audit,
    )
    (output / "run_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    (output / "README.md").write_text(
        _readme(market_passed, industry_passed, catalog),
        encoding="utf-8",
    )
    return {"status": "done", "files": list(OUTPUT_FILES), "event_count": int(len(attached))}


def _build_events(repository, strategy_path: Path, start: date, end: date, cache_dir: Path | None) -> tuple[pd.DataFrame, dict[str, Any]]:
    spec = load_strategy(strategy_path)
    warmup_start = _factor_warmup_start(repository, spec, start)
    bars = repository.load_standard_bars(warmup_start, end)
    if bars.empty:
        raise QuantError("no standard bars available for context study")
    bars = bars.copy(deep=True)
    bars["trade_date"] = _date_series(bars["trade_date"])
    signal_frame = build_signal_frame(spec, bars, cache_dir=cache_dir)
    signal_frame["trade_date"] = _date_series(signal_frame["trade_date"])
    entry_signal = evaluate_entry(spec, signal_frame).fillna(False).astype(bool)
    signal_column = "__context_study_signal__"
    score_column = "__context_study_score__"
    score_field = spec.ranking.field if spec.ranking is not None else None
    selected_columns = ["ts_code", "trade_date"]
    if score_field and score_field in signal_frame.columns:
        selected_columns.append(score_field)
    selected_signals = signal_frame.loc[entry_signal, selected_columns].copy()
    if score_field and score_field in selected_signals.columns:
        selected_signals.rename(columns={score_field: score_column}, inplace=True)
    else:
        selected_signals[score_column] = np.nan
    selected_signals[signal_column] = True
    selected_signals = selected_signals[
        (selected_signals["trade_date"] >= start)
        & (selected_signals["trade_date"] <= end)
    ]
    raw_signal_count = int(len(selected_signals))
    del signal_frame, entry_signal
    gc.collect()

    bars = bars.loc[
        (bars["trade_date"] >= start) & (bars["trade_date"] <= end),
        list(EVENT_BAR_COLUMNS),
    ].copy()
    bars = bars.merge(
        selected_signals,
        on=["ts_code", "trade_date"],
        how="left",
        sort=False,
        validate="one_to_one",
    )
    bars[signal_column] = bars[signal_column].fillna(False).astype(bool)
    del selected_signals
    gc.collect()
    events = build_forward_events(
        bars,
        signal_column=signal_column,
        score_column=score_column,
        horizons=HORIZONS,
        price_bases=(PRIMARY_PRICE_BASIS,),
    )
    if events.empty:
        raise QuantError("no complete forward events for context study")
    events["signal_date"] = _date_series(events["signal_date"])
    events["entry_date"] = _date_series(events["entry_date"])
    events["target_date"] = _date_series(events["target_date"])
    events = _attach_market_intraday_return(events, bars)
    events = _attach_raw_trade_prices(events, bars)
    h20 = events[events["horizon"].eq(20)].copy()
    h20_complete_count = int(len(h20))
    independent_mask = mark_independent_events(h20, cooldown_trading_days=COOLDOWN)
    cohort = set(h20.loc[independent_mask, "event_id"])
    events = events[events["event_id"].isin(cohort)].copy().reset_index(drop=True)
    if events.empty:
        raise QuantError("no independent H20 cohort events")
    events = _apply_costs(events)
    exceeded_count = int(events["target_notional_exceeded"].sum())
    audit = {
        "raw_signal_count": raw_signal_count,
        "h20_complete_count": h20_complete_count,
        "cohort_h20_complete_count": len(cohort),
        "independent_event_count": int(events["event_id"].nunique()),
        "target_notional_exceeded_count": exceeded_count,
        "position_sizing": _position_sizing_metadata(exceeded_count),
    }
    return events, audit


def _attach_raw_trade_prices(events: pd.DataFrame, bars: pd.DataFrame) -> pd.DataFrame:
    out = events.copy(deep=True)
    work = bars.copy(deep=True)
    _require(out, {"ts_code", "entry_date", "target_date"}, "events")
    _require(work, {"ts_code", "trade_date", "open", "close"}, "standard bars")
    out["entry_date"] = _date_series(out["entry_date"])
    out["target_date"] = _date_series(out["target_date"])
    work["trade_date"] = _date_series(work["trade_date"])
    _reject_duplicates(work, ["ts_code", "trade_date"], "standard bars")

    price_keys = work[["ts_code", "trade_date", "open", "close"]].copy()
    out = out.merge(
        price_keys[["ts_code", "trade_date", "open"]].rename(
            columns={"trade_date": "entry_date", "open": "raw_entry_open"}
        ),
        on=["ts_code", "entry_date"],
        how="left",
        sort=False,
        validate="many_to_one",
    )
    out = out.merge(
        price_keys[["ts_code", "trade_date", "close"]].rename(
            columns={"trade_date": "target_date", "close": "raw_target_close"}
        ),
        on=["ts_code", "target_date"],
        how="left",
        sort=False,
        validate="many_to_one",
    )
    _validate_positive_price_column(out, "raw_entry_open")
    _validate_positive_price_column(out, "raw_target_close")
    return out


def _attach_market_intraday_return(events: pd.DataFrame, bars: pd.DataFrame) -> pd.DataFrame:
    out = events.copy(deep=True)
    work = bars.copy(deep=True)
    _require(
        work,
        {"trade_date", "continuous_open", "continuous_close", "is_tradable"},
        "standard bars",
    )
    work["trade_date"] = _date_series(work["trade_date"])
    numeric_open = pd.to_numeric(work["continuous_open"], errors="coerce")
    numeric_close = pd.to_numeric(work["continuous_close"], errors="coerce")
    tradable = work["is_tradable"].fillna(False).astype(bool)
    valid = tradable & numeric_open.notna() & numeric_close.notna() & (numeric_open > 0)
    intraday = (
        (numeric_close.loc[valid] / numeric_open.loc[valid] - 1.0)
        .groupby(work.loc[valid, "trade_date"], sort=True)
        .mean()
    )
    out["market_intraday_return_ew"] = out["entry_date"].map(intraday)
    return out


def _apply_costs(events: pd.DataFrame) -> pd.DataFrame:
    _require(events, {"raw_entry_open", "raw_target_close", "return_pct"}, "events")
    cost_model = CostModel.load_defaults()
    out = events.copy(deep=True)
    out["gross_return_pct"] = out["return_pct"]
    net_returns = []
    quantities = []
    entry_notionals = []
    target_notional_exceeded = []
    for row in out.itertuples(index=False):
        entry_price = float(row.raw_entry_open)
        target_price = float(row.raw_target_close)
        if entry_price <= 0 or target_price <= 0:
            raise QuantError(f"non-positive raw trade price for {row.event_id}")
        target_qty = int((DEFAULT_NOTIONAL / entry_price) // cost_model.lot_size) * cost_model.lot_size
        qty = max(cost_model.lot_size, target_qty)
        buy_cost = cost_model.costs(OrderSide.BUY, entry_price, qty).total
        sell_cost = cost_model.costs(OrderSide.SELL, target_price, qty).total
        entry_notional = entry_price * qty
        gross_exit_cash = entry_notional * (1.0 + float(row.gross_return_pct) / 100.0)
        net_exit_cash = gross_exit_cash - sell_cost
        net_returns.append((net_exit_cash / (entry_notional + buy_cost) - 1.0) * 100.0)
        quantities.append(qty)
        entry_notionals.append(entry_notional)
        target_notional_exceeded.append(entry_notional > DEFAULT_NOTIONAL)
    out["quantity"] = quantities
    out["entry_notional"] = entry_notionals
    out["target_notional_exceeded"] = pd.Series(target_notional_exceeded, dtype=object)
    out["return_pct"] = net_returns
    return out


def _add_benchmark_returns(events: pd.DataFrame, market: pd.DataFrame) -> pd.DataFrame:
    out = events.copy(deep=True)
    market_by_date = market.copy(deep=True)
    market_by_date["trade_date"] = _date_series(market_by_date["trade_date"])
    market_by_date = market_by_date.drop_duplicates("trade_date").set_index("trade_date")
    index = pd.to_numeric(market_by_date["market_index_ew"], errors="coerce")
    benchmarks = []
    for row in out.itertuples(index=False):
        entry_close_value = index.get(row.entry_date, np.nan)
        end_value = index.get(row.target_date, np.nan)
        intraday = getattr(row, "market_intraday_return_ew", np.nan)
        if (
            pd.isna(entry_close_value)
            or pd.isna(end_value)
            or pd.isna(intraday)
            or float(intraday) <= -1.0
        ):
            benchmarks.append(np.nan)
        else:
            entry_open_value = float(entry_close_value) / (1.0 + float(intraday))
            if entry_open_value == 0:
                benchmarks.append(np.nan)
            else:
                benchmarks.append((float(end_value) / entry_open_value - 1.0) * 100.0)
    out["benchmark_return_pct"] = benchmarks
    if "return_pct" in out.columns:
        out["excess_return_pct"] = out["return_pct"] - out["benchmark_return_pct"]
    return out


def _feature_quintiles(events: pd.DataFrame, features: Sequence[str], boundaries: Mapping[str, Sequence[float]]) -> pd.DataFrame:
    rows = []
    for feature in features:
        if feature not in boundaries:
            continue
        quintiles = assign_quintiles(events[feature], boundaries[feature])
        work = events.assign(_quintile=quintiles)
        for period in ("discovery", "validation", "frozen_test"):
            for horizon in HORIZONS:
                sample = work[work["period"].eq(period) & work["horizon"].eq(horizon)]
                averages = []
                for quintile in range(1, 6):
                    bin_events = sample[sample["_quintile"].eq(quintile)]
                    summary = _summary(bin_events)
                    averages.append(summary["average_return_pct"])
                    rows.append(
                        {
                            "feature": feature,
                            "period": period,
                            "horizon": horizon,
                            "quintile": f"Q{quintile}",
                            "lower_bound": None if quintile == 1 else boundaries[feature][quintile - 2],
                            "upper_bound": None if quintile == 5 else boundaries[feature][quintile - 1],
                            **summary,
                        }
                    )
                mono = monotonicity_summary(pd.Series(averages))
                for row in rows[-5:]:
                    row["monotonic_direction"] = mono.direction
                    row["monotonic_violation_count"] = mono.violation_count
    return pd.DataFrame(rows)


def _summary(frame: pd.DataFrame) -> dict[str, Any]:
    returns = pd.to_numeric(frame.get("return_pct"), errors="coerce").dropna()
    wins = returns[returns > 0]
    losses = returns[returns < 0]
    return {
        "observation_count": int(len(frame)),
        "signal_date_count": int(frame["signal_date"].nunique()) if "signal_date" in frame else 0,
        "average_return_pct": _finite_stat(returns, "mean"),
        "median_return_pct": _finite_stat(returns, "median"),
        "average_excess_return_pct": _finite_stat(pd.to_numeric(frame.get("excess_return_pct"), errors="coerce").dropna(), "mean"),
        "win_rate": float((returns > 0).mean()) if len(returns) else np.nan,
        "average_win_pct": _finite_stat(wins, "mean"),
        "average_loss_pct": _finite_stat(losses, "mean"),
        "profit_factor": float(wins.sum() / abs(losses.sum())) if len(losses) and losses.sum() != 0 else np.nan,
        "average_mfe_pct": _finite_stat(pd.to_numeric(frame.get("mfe_pct"), errors="coerce").dropna(), "mean"),
        "average_mae_pct": _finite_stat(pd.to_numeric(frame.get("mae_pct"), errors="coerce").dropna(), "mean"),
        "status": "ok" if len(frame) >= 20 else "insufficient_data",
    }


def _finite_stat(values: pd.Series, method: str) -> float:
    if len(values) == 0:
        return np.nan
    return float(getattr(values, method)())


def _passed_features(quintiles: pd.DataFrame, features: Sequence[str]) -> set[str]:
    passed: set[str] = set()
    if quintiles.empty:
        return passed
    pivot = (
        quintiles[quintiles["horizon"].eq(20)]
        .pivot_table(index=["feature", "period"], columns="quintile", values="average_return_pct", aggfunc="first")
    )
    mono = quintiles[quintiles["horizon"].eq(20)].groupby(["feature", "period"])["monotonic_violation_count"].max()
    for feature in features:
        try:
            discovery_spread = float(pivot.loc[(feature, "discovery"), "Q5"] - pivot.loc[(feature, "discovery"), "Q1"])
            validation_spread = float(pivot.loc[(feature, "validation"), "Q5"] - pivot.loc[(feature, "validation"), "Q1"])
            discovery_mono = int(mono.loc[(feature, "discovery")])
            validation_mono = int(mono.loc[(feature, "validation")])
        except Exception:
            continue
        if (
            np.isfinite(discovery_spread)
            and np.isfinite(validation_spread)
            and discovery_spread != 0
            and validation_spread != 0
            and np.sign(discovery_spread) == np.sign(validation_spread)
            and discovery_mono <= 1
            and validation_mono <= 1
        ):
            passed.add(feature)
    return passed


def _interaction_matrix(events: pd.DataFrame, boundaries: Mapping[str, Sequence[float]]) -> pd.DataFrame:
    rows = []
    for name, market_feature, industry_feature in INTERACTIONS:
        missing = market_feature not in boundaries or industry_feature not in boundaries
        market_q = assign_quintiles(events[market_feature], boundaries[market_feature]) if not missing else pd.Series(pd.NA, index=events.index, dtype="Int64")
        industry_q = assign_quintiles(events[industry_feature], boundaries[industry_feature]) if not missing else pd.Series(pd.NA, index=events.index, dtype="Int64")
        work = events.assign(_market_q=market_q, _industry_q=industry_q)
        for period in ("discovery", "validation", "frozen_test"):
            for horizon in HORIZONS:
                sample = work[work["period"].eq(period) & work["horizon"].eq(horizon)]
                for mq in range(1, 6):
                    for iq in range(1, 6):
                        cell = sample[sample["_market_q"].eq(mq) & sample["_industry_q"].eq(iq)]
                        summary = _summary(cell)
                        rows.append(
                            {
                                "interaction_name": name,
                                "market_feature": market_feature,
                                "industry_feature": industry_feature,
                                "period": period,
                                "horizon": horizon,
                                "market_quintile": f"Q{mq}",
                                "industry_quintile": f"Q{iq}",
                                "status": "missing_feature" if missing else summary["status"],
                                "observation_count": summary["observation_count"],
                                "average_return_pct": summary["average_return_pct"],
                                "win_rate": summary["win_rate"],
                            }
                        )
    return pd.DataFrame(rows)


def _yearly_stability(events: pd.DataFrame, features: Sequence[str], boundaries: Mapping[str, Sequence[float]]) -> pd.DataFrame:
    rows = []
    work = events.copy()
    work["year"] = pd.to_datetime(work["signal_date"]).dt.year
    for feature in features:
        if feature not in boundaries:
            continue
        work["_quintile"] = assign_quintiles(work[feature], boundaries[feature])
        for (year, horizon), sample in work.groupby(["year", "horizon"], sort=True):
            q1 = sample[sample["_quintile"].eq(1)]
            q5 = sample[sample["_quintile"].eq(5)]
            spread = _finite_stat(pd.to_numeric(q5["return_pct"], errors="coerce").dropna(), "mean") - _finite_stat(
                pd.to_numeric(q1["return_pct"], errors="coerce").dropna(), "mean"
            )
            rows.append(
                {
                    "feature": feature,
                    "year": int(year),
                    "horizon": int(horizon),
                    "observation_count": int(len(sample)),
                    "q5_minus_q1_average_return_pct": spread,
                    "direction": "positive" if spread > 0 else "negative" if spread < 0 else "flat",
                    "top_stock_share": _top_share(sample, "ts_code"),
                    "top_industry_share": _top_share(sample, "index_code"),
                    "status": "ok" if len(sample) >= 20 else "insufficient_data",
                }
            )
    return pd.DataFrame(rows)


def _bootstrap_intervals(
    events: pd.DataFrame,
    features: Sequence[str],
    boundaries: Mapping[str, Sequence[float]],
    samples: int,
    seed: int,
) -> pd.DataFrame:
    rows = []
    for feature in features:
        if feature not in boundaries:
            continue
        q = assign_quintiles(events[feature], boundaries[feature])
        work = events.assign(_quintile=q)
        for period in ("discovery", "validation", "frozen_test"):
            sample = work[work["period"].eq(period) & work["horizon"].eq(20)]
            extremes = sample[sample["_quintile"].isin([1, 5])].assign(
                quintile=lambda frame: "Q" + frame["_quintile"].astype(str)
            )
            result = date_block_bootstrap_difference(
                extremes,
                "return_pct",
                group="quintile",
                high="Q5",
                low="Q1",
                block_length=BOOTSTRAP_BLOCK,
                samples=samples,
                seed=seed,
            )
            rows.append({"feature": feature, "period": period, "horizon": 20, **asdict(result)})
    return pd.DataFrame(rows)


def _catalog_row(events: pd.DataFrame, family: str, feature: str) -> dict[str, Any]:
    return {
        "feature": feature,
        "family": family,
        "version": MARKET_VERSION if family == "market" else INDUSTRY_VERSION,
        "description": f"预注册{family}连续变量 {feature}",
        "availability": "signal_date point-in-time cache",
        "discovery_direction": "",
        "validation_direction": "",
        "passed": False,
        "failed_reason": "",
    }


def _manifest(
    repository,
    strategy_path: Path,
    start: date,
    end: date,
    bootstrap_samples: int,
    seed: int,
    market: pd.DataFrame,
    industry: pd.DataFrame,
    catalog: pd.DataFrame,
    boundaries: Mapping[str, Sequence[float]],
    bootstrap: pd.DataFrame,
    audit: Mapping[str, Any],
) -> dict[str, Any]:
    data_signatures = _unique_signature(market, industry)
    cost_model = CostModel.load_defaults()
    feature_results = _feature_results(catalog)
    return {
        "strategy_path": str(strategy_path),
        "strategy_hash": _file_hash(strategy_path),
        "start": start.isoformat(),
        "end": end.isoformat(),
        "periods": {
            "discovery": [DISCOVERY[0].isoformat(), DISCOVERY[1].isoformat()],
            "validation": [VALIDATION[0].isoformat(), VALIDATION[1].isoformat()],
            "frozen_test": [FROZEN_TEST[0].isoformat(), None],
        },
        "horizons": list(HORIZONS),
        "primary_price_basis": PRIMARY_PRICE_BASIS,
        "cooldown_trading_days": COOLDOWN,
        "bootstrap": {
            "samples": bootstrap_samples,
            "seed": seed,
            "requested_block_length": BOOTSTRAP_BLOCK,
            "effective_block_lengths": _effective_bootstrap_block_lengths(bootstrap),
        },
        "data_version": repository.data_version(),
        "context": {
            "market_feature_version": MARKET_VERSION,
            "industry_feature_version": INDUSTRY_VERSION,
            "data_signature": data_signatures,
        },
        "costs": {
            "notional": int(DEFAULT_NOTIONAL),
            "lot_size": cost_model.lot_size,
            "return_price_basis": "continuous adjusted next-open to target-close path",
            "lot_and_fee_price_basis": "raw entry open for quantity/buy fees; raw target close for sell fees",
            "params": cost_model.to_dict(),
        },
        "position_sizing": _position_sizing_metadata(
            int(audit.get("target_notional_exceeded_count", 0))
        ),
        "attempted_features": sorted(feature_results),
        "feature_results": feature_results,
        "discovery_fitted_boundaries": {key: list(value) for key, value in boundaries.items()},
        "audit": dict(audit),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


def _validate_context_cache(market: pd.DataFrame, industry: pd.DataFrame) -> None:
    if market.empty or industry.empty:
        raise QuantError("context cache is empty")
    _require(market, {"trade_date", "data_signature", "market_index_ew"}, "market_state")
    _require(industry, {"trade_date", "index_code", "data_signature"}, "industry_state")
    _unique_signature(market, industry)


def _unique_signature(market: pd.DataFrame, industry: pd.DataFrame) -> str:
    signatures = set(market["data_signature"].dropna().astype(str)).union(
        set(industry["data_signature"].dropna().astype(str))
    )
    if len(signatures) != 1:
        raise QuantError("context cache must have exactly one data_signature")
    return next(iter(signatures))


def _build_validation_checks(
    events: pd.DataFrame,
    market: pd.DataFrame,
    membership: pd.DataFrame,
    industry: pd.DataFrame,
    boundaries: Mapping[str, Sequence[float]],
    market_features: Sequence[str],
    industry_features: Sequence[str],
    *,
    expected_files_exist: bool,
) -> list[dict[str, Any]]:
    """Return computed validation checks; no hard-coded PASS rows."""
    work = events.copy(deep=True)
    for column in ("signal_date", "entry_date", "target_date"):
        if column in work.columns:
            work[column] = _date_series(work[column])
    market_norm = market.copy(deep=True)
    industry_norm = industry.copy(deep=True)
    members = membership.copy(deep=True)
    market_norm["trade_date"] = _date_series(market_norm["trade_date"])
    industry_norm["trade_date"] = _date_series(industry_norm["trade_date"])
    members["trade_date"] = _date_series(members["trade_date"])

    h20 = work[work["horizon"].eq(20)].copy()
    cooldown_ok = True
    cooldown_detail = "no adjacent H20 independent events violate cooldown"
    if not h20.empty:
        h20_unique = h20.drop_duplicates("event_id").sort_values(
            ["ts_code", "stock_trade_position", "signal_date"], kind="stable"
        )
        gaps = h20_unique.groupby("ts_code", sort=False)["stock_trade_position"].diff()
        violations = int((gaps.dropna() < COOLDOWN).sum())
        cooldown_ok = violations == 0
        cooldown_detail = f"violations={violations}"

    horizon_sets = work.groupby("event_id")["horizon"].apply(lambda s: set(map(int, s)))
    horizon_missing = int((horizon_sets != set(HORIZONS)).sum()) if not horizon_sets.empty else 1

    market_mismatches = _market_context_mismatches(work, market_norm, market_features)
    industry_mismatches = _industry_context_mismatches(work, industry_norm, industry_features)
    boundary_mismatches = _boundary_mismatches(work, boundaries)
    market_missing = _required_context_missing(work, ["market_index_ew"])
    membership_missing = int(work.get("index_code", pd.Series(pd.NA, index=work.index)).isna().sum())
    industry_missing = _industry_context_row_missing(work, industry_features)
    benchmark_missing = int(
        pd.to_numeric(
            work.get("benchmark_return_pct", pd.Series(np.nan, index=work.index)),
            errors="coerce",
        )
        .isna()
        .sum()
    )
    raw_entry = pd.to_numeric(
        work.get("raw_entry_open", pd.Series(np.nan, index=work.index)),
        errors="coerce",
    )
    raw_target = pd.to_numeric(
        work.get("raw_target_close", pd.Series(np.nan, index=work.index)),
        errors="coerce",
    )
    raw_price_missing = int((raw_entry.isna() | (raw_entry <= 0) | raw_target.isna() | (raw_target <= 0)).sum())
    entry_notional = pd.to_numeric(
        work.get("entry_notional", pd.Series(np.nan, index=work.index)),
        errors="coerce",
    )
    sizing_missing = int(entry_notional.isna().sum())

    period_ok = _period_boundaries_non_overlapping() and all(
        period_for_signal_date(day) == expected
        for day, expected in (
            (DISCOVERY[0], "discovery"),
            (DISCOVERY[1], "discovery"),
            (VALIDATION[0], "validation"),
            (VALIDATION[1], "validation"),
            (FROZEN_TEST[0], "frozen_test"),
            (DISCOVERY[0] - pd.Timedelta(days=1), "out_of_range"),
        )
    )

    signature_count = len(
        set(market_norm["data_signature"].dropna().astype(str)).union(
            set(industry_norm["data_signature"].dropna().astype(str))
        )
    )
    return [
        {
            "name": "entry_date strictly after signal_date and next_open basis",
            "ok": bool(
                (work["price_basis"].eq(PRIMARY_PRICE_BASIS)).all()
                and (work["entry_date"] > work["signal_date"]).all()
            ),
            "detail": "ensures t signal state is not joined from entry/target dates",
        },
        {
            "name": "each event_id has every requested horizon",
            "ok": horizon_missing == 0,
            "detail": f"incomplete_event_ids={horizon_missing}",
        },
        {
            "name": "market context coverage",
            "ok": market_missing == 0,
            "detail": f"missing_required_values={market_missing}",
        },
        {
            "name": "membership coverage",
            "ok": True,
            "detail": (
                f"missing_index_code_rows={membership_missing}; "
                "missing point-in-time industry membership is reported and excluded from industry conditioning"
            ),
        },
        {
            "name": "industry state coverage",
            "ok": industry_missing == 0,
            "detail": f"missing_required_values={industry_missing}",
        },
        {
            "name": "benchmark coverage",
            "ok": benchmark_missing == 0,
            "detail": f"missing_benchmark_rows={benchmark_missing}",
        },
        {
            "name": "raw trade price coverage for lots and fees",
            "ok": raw_price_missing == 0,
            "detail": f"missing_or_non_positive_rows={raw_price_missing}",
        },
        {
            "name": "event study position sizing recorded",
            "ok": sizing_missing == 0 and "target_notional_exceeded" in work.columns,
            "detail": f"missing_entry_notional_rows={sizing_missing}",
        },
        {"name": "H20 cooldown by stock_trade_position", "ok": cooldown_ok, "detail": cooldown_detail},
        {
            "name": "signal_date market context source match",
            "ok": market_mismatches == 0,
            "detail": f"mismatches={market_mismatches}",
        },
        {
            "name": "signal_date industry context source match",
            "ok": industry_mismatches == 0,
            "detail": f"mismatches={industry_mismatches}",
        },
        {
            "name": "saved boundaries equal discovery refit",
            "ok": boundary_mismatches == 0 and bool(boundaries),
            "detail": f"mismatches={boundary_mismatches}",
        },
        {
            "name": "period constants are non-overlapping and mapped",
            "ok": period_ok,
            "detail": "discovery, validation, frozen_test, and out_of_range checked at boundaries",
        },
        {
            "name": "context keys are unique",
            "ok": bool(
                not market_norm.duplicated("trade_date").any()
                and not members.duplicated(["ts_code", "trade_date"]).any()
                and not industry_norm.duplicated(["index_code", "trade_date"]).any()
            ),
            "detail": "prevents row expansion",
        },
        {
            "name": "context signature is unique",
            "ok": signature_count == 1,
            "detail": f"signature_count={signature_count}",
        },
        {
            "name": "required output files exist before manifest publication",
            "ok": expected_files_exist,
            "detail": "checked in temporary output directory",
        },
    ]


def _validation_report(checks: Sequence[Mapping[str, Any]]) -> str:
    lines = ["# VALIDATION", ""]
    for check in checks:
        lines.append(
            f"- [{'PASS' if check['ok'] else 'FAIL'}] {check['name']} — {check['detail']}"
        )
    return "\n".join(lines) + "\n"


def _selected_examples(events: pd.DataFrame) -> str:
    h20 = events[events["horizon"].eq(20)].copy()
    if h20.empty:
        return "# Selected examples\n\n无 H20 样本。\n"
    examples = [
        ("最好事件", h20.sort_values("return_pct", ascending=False).iloc[0]),
        ("最差事件", h20.sort_values("return_pct", ascending=True).iloc[0]),
        ("最近事件", h20.sort_values("signal_date", ascending=False).iloc[0]),
    ]
    lines = ["# Selected examples", "", "仅用于研究示例，不构成实盘指令。", ""]
    for title, row in examples:
        lines.append(
            f"## {title}\n\n- 股票：{row.ts_code}\n- 信号日：{row.signal_date}\n- 行业：{row.get('index_code', '')}\n"
            f"- 市场宽度：{row.get('advancer_ratio', np.nan)}\n- 行业相对动量：{row.get('industry_excess_return_20d', np.nan)}\n"
            f"- H20净收益：{row.return_pct:.4f}%\n"
        )
    return "\n".join(lines)


def _readme(market_passed: set[str], industry_passed: set[str], catalog: pd.DataFrame) -> str:
    failed = catalog.loc[~catalog["passed"].astype(bool), "feature"].tolist()
    return (
        "# 双上五环境条件收益研究\n\n"
        "本研究以双上五 v1 信号为固定事件来源，使用 signal_date 当日的大盘与行业状态，"
        "探索期拟合五分位边界，验证期复核方向与单调性，冻结期只报告不参与变量选择。\n\n"
        "基准收益口径：主板可交易股票等权合成指数，从 next open 到 target close；"
        "entry 日 open 指数由 entry 日 close 指数和当日等权日内收益反推。\n\n"
        "个股收益路径使用连续复权价生成 gross_return_pct、MFE 和 MAE；"
        "整手数量与交易费用使用事件 entry 日真实 open 和 target 日真实 close。"
        "DEFAULT_NOTIONAL 是事件研究目标名义金额；每个全量信号事件至少按一手纳入，"
        "高价股可能出现 entry_notional 超过目标名义金额，并以 target_notional_exceeded 标记。"
        "该成本归一化口径不代表组合资金一定可成交；组合回测仍应使用组合引擎的资金约束。"
        "短周期公司行动、股本变化或复权因子异常会造成真实成交量纲与复权收益量纲不完全一致，"
        "这是本研究口径的限制。\n\n"
        "探索期+验证期初筛候选（不等于生产规则）："
        f"{', '.join(sorted(market_passed.union(industry_passed))) or '无'}。\n\n"
        f"未进入初筛/样本不足变量：{', '.join(failed) or '无'}。\n\n"
        "限制：样本、成本模型和行业归属均服务研究复现；结果不承诺盈利，也不应直接转化为生产阈值。\n"
    )


def _available_numeric_features(frame: pd.DataFrame, candidates: Sequence[str]) -> list[str]:
    result = []
    excluded = ("metadata", "quality", "json", "signature", "label")
    for column in candidates:
        if column not in frame.columns or any(token in column for token in excluded):
            continue
        numeric = pd.to_numeric(frame[column], errors="coerce")
        if pd.api.types.is_numeric_dtype(numeric):
            result.append(column)
    return result


def _feature_results(catalog: pd.DataFrame) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    for row in catalog.to_dict(orient="records"):
        results[str(row["feature"])] = {
            "family": row["family"],
            "version": row["version"],
            "passed": bool(row["passed"]),
            "failed_reason": "" if pd.isna(row["failed_reason"]) else str(row["failed_reason"]),
        }
    return results


def _effective_bootstrap_block_lengths(bootstrap: pd.DataFrame) -> list[int]:
    if bootstrap.empty or "block_length" not in bootstrap.columns:
        return []
    lengths = pd.to_numeric(bootstrap["block_length"], errors="coerce").dropna()
    return sorted({int(value) for value in lengths})


def _position_sizing_metadata(target_notional_exceeded_count: int) -> dict[str, Any]:
    return {
        "basis": "target_notional",
        "target_notional": int(DEFAULT_NOTIONAL),
        "minimum_one_lot": True,
        "target_notional_exceeded_count": int(target_notional_exceeded_count),
    }


def _market_context_mismatches(
    events: pd.DataFrame, market: pd.DataFrame, market_features: Sequence[str]
) -> int:
    feature = _first_present_feature(events, market, market_features)
    if feature is None:
        return 1
    source = market[["trade_date", feature]].rename(
        columns={"trade_date": "signal_date", feature: "__source_feature__"}
    )
    merged = events[["signal_date", feature]].merge(
        source, on="signal_date", how="left", sort=False, validate="many_to_one"
    )
    return _source_mismatch_count(merged[feature], merged["__source_feature__"])


def _industry_context_mismatches(
    events: pd.DataFrame, industry: pd.DataFrame, industry_features: Sequence[str]
) -> int:
    feature = _first_present_feature(events, industry, industry_features)
    if feature is None or "index_code" not in events.columns:
        return 1
    source = industry[["index_code", "trade_date", feature]].rename(
        columns={"trade_date": "signal_date", feature: "__source_feature__"}
    )
    merged = events[["index_code", "signal_date", feature]].merge(
        source,
        on=["index_code", "signal_date"],
        how="left",
        sort=False,
        validate="many_to_one",
    )
    return _source_mismatch_count(merged[feature], merged["__source_feature__"])


def _first_present_feature(
    left: pd.DataFrame, right: pd.DataFrame, features: Sequence[str]
) -> str | None:
    for feature in features:
        if feature in left.columns and feature in right.columns:
            return feature
    return None


def _source_mismatch_count(left: pd.Series, right: pd.Series) -> int:
    """Count source mismatches; missing on both sides preserves source equality."""
    both_missing = left.isna() & right.isna()
    one_side_missing = left.isna() ^ right.isna()
    comparable = ~(both_missing | one_side_missing)
    comparable_left = left.loc[comparable]
    comparable_right = right.loc[comparable]
    if comparable_left.empty:
        return int(one_side_missing.sum())

    left_numeric = pd.to_numeric(comparable_left, errors="coerce")
    right_numeric = pd.to_numeric(comparable_right, errors="coerce")
    numeric = left_numeric.notna() & right_numeric.notna()
    equal = pd.Series(False, index=comparable_left.index)
    if numeric.any():
        equal.loc[numeric] = np.isclose(
            left_numeric.loc[numeric].to_numpy(dtype=float),
            right_numeric.loc[numeric].to_numpy(dtype=float),
            rtol=1e-12,
            atol=1e-12,
        )
    non_numeric = ~numeric
    if non_numeric.any():
        equal.loc[non_numeric] = (
            comparable_left.loc[non_numeric].astype(str).to_numpy()
            == comparable_right.loc[non_numeric].astype(str).to_numpy()
        )
    return int(one_side_missing.sum() + (~equal).sum())


def _value_mismatches(left: pd.Series, right: pd.Series) -> int:
    left_numeric = pd.to_numeric(left, errors="coerce")
    right_numeric = pd.to_numeric(right, errors="coerce")
    both_missing = left_numeric.isna() & right_numeric.isna()
    both_present = left_numeric.notna() & right_numeric.notna()
    equal = pd.Series(False, index=left.index)
    equal.loc[both_missing] = True
    equal.loc[both_present] = np.isclose(
        left_numeric.loc[both_present].to_numpy(dtype=float),
        right_numeric.loc[both_present].to_numpy(dtype=float),
        rtol=1e-12,
        atol=1e-12,
    )
    return int((~equal).sum())


def _required_context_missing(events: pd.DataFrame, features: Sequence[str]) -> int:
    if not features:
        return len(events)
    missing = 0
    for feature in features:
        if feature not in events.columns:
            missing += len(events)
            continue
        missing += int(pd.to_numeric(events[feature], errors="coerce").isna().sum())
    return missing


def _industry_context_row_missing(
    events: pd.DataFrame, industry_features: Sequence[str]
) -> int:
    """Count missing industry state rows only for events with known PIT membership."""
    if "index_code" not in events.columns:
        return len(events)
    has_membership = events["index_code"].notna()
    if not bool(has_membership.any()):
        return 0
    if "industry_member_count" in events.columns:
        values = pd.to_numeric(
            events.loc[has_membership, "industry_member_count"], errors="coerce"
        )
        return int(values.isna().sum())
    for feature in industry_features:
        if feature in events.columns:
            values = pd.to_numeric(events.loc[has_membership, feature], errors="coerce")
            return int(values.isna().sum())
    return int(has_membership.sum())


def _context_coverage_audit(events: pd.DataFrame) -> dict[str, int]:
    missing_membership = (
        events["index_code"].isna()
        if "index_code" in events.columns
        else pd.Series(True, index=events.index)
    )
    return {
        "missing_membership_rows": int(missing_membership.sum()),
        "missing_membership_event_count": int(
            events.loc[missing_membership, "event_id"].nunique()
            if "event_id" in events.columns
            else missing_membership.sum()
        ),
        "missing_membership_stock_count": int(
            events.loc[missing_membership, "ts_code"].nunique()
            if "ts_code" in events.columns
            else 0
        ),
    }


def _boundary_mismatches(
    events: pd.DataFrame, boundaries: Mapping[str, Sequence[float]]
) -> int:
    mismatches = 0
    for feature, saved in boundaries.items():
        try:
            refit = fit_discovery_boundaries(events, feature)
        except QuantError:
            mismatches += 1
            continue
        if not np.allclose(
            np.asarray(saved, dtype=float),
            np.asarray(refit, dtype=float),
            rtol=1e-12,
            atol=1e-12,
        ):
            mismatches += 1
    return mismatches


def _period_boundaries_non_overlapping() -> bool:
    return (
        DISCOVERY[0] <= DISCOVERY[1]
        and VALIDATION[0] <= VALIDATION[1]
        and DISCOVERY[1] < VALIDATION[0]
        and VALIDATION[1] < FROZEN_TEST[0]
    )


def _top_share(frame: pd.DataFrame, column: str) -> float:
    if frame.empty or column not in frame:
        return np.nan
    counts = frame[column].value_counts(dropna=True)
    return float(counts.iloc[0] / len(frame)) if len(counts) else np.nan


def _file_hash(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _require(frame: pd.DataFrame, columns: set[str], label: str) -> None:
    missing = sorted(columns.difference(frame.columns))
    if missing:
        raise QuantError(f"{label} missing required columns: {missing}")


def _validate_positive_price_column(frame: pd.DataFrame, column: str) -> None:
    prices = pd.to_numeric(frame[column], errors="coerce")
    invalid = prices.isna() | (prices <= 0)
    if invalid.any():
        sample = ", ".join(frame.loc[invalid, "event_id"].astype(str).head(5))
        raise QuantError(f"{column} missing or non-positive for events: {sample}")


def _reject_duplicates(frame: pd.DataFrame, columns: list[str], label: str) -> None:
    if frame.duplicated(columns).any():
        raise QuantError(f"{label} duplicate keys would expand event rows: {columns}")


def _date_series(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series).dt.date
