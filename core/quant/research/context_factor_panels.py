"""Construct compact outcome panels from the calendar-labelled event cache."""
from __future__ import annotations

import numpy as np
import pandas as pd


def _outcomes(events: pd.DataFrame) -> pd.DataFrame:
    required = {"signal_date", "status", "entered", "net_return_pct", "adjustment_changed"}
    missing = required.difference(events.columns)
    if missing:
        raise ValueError(f"missing event columns: {sorted(missing)}")
    frame = events.copy()
    frame["signal_date"] = pd.to_datetime(frame.signal_date)
    returns = pd.to_numeric(frame.net_return_pct, errors="coerce")
    closed = frame.status.eq("closed")
    entered = frame.entered.eq(True)
    frame["complete"] = returns.where(closed)
    frame["stress"] = np.where(closed, returns, np.where(entered, -100.0, 0.0))
    frame["win"] = frame.complete.gt(0).where(frame.complete.notna())
    frame["win_amount"] = frame.complete.clip(lower=0)
    frame["loss_amount"] = -frame.complete.clip(upper=0)
    frame["no_adjustment_complete"] = frame.complete.where(~frame.adjustment_changed.eq(True))
    frame["_closed"] = closed.astype(int)
    frame["_entered"] = entered.astype(int)
    return frame


def _aggregate(frame: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    return (
        frame.groupby(keys, sort=True, dropna=False)
        .agg(
            attempts=("signal_date", "size"),
            entered=("_entered", "sum"),
            closed=("_closed", "sum"),
            mean_net=("complete", "mean"),
            median_net=("complete", "median"),
            stress_mean=("stress", "mean"),
            wins=("win", "sum"),
            win_sum=("win_amount", "sum"),
            loss_sum=("loss_amount", "sum"),
            no_adjustment_mean=("no_adjustment_complete", "mean"),
        )
        .reset_index()
    )


def build_market_day_panel(events: pd.DataFrame) -> pd.DataFrame:
    frame = _outcomes(events)
    keys = ["signal_date"]
    if "period" in frame:
        keys.append("period")
    return _aggregate(frame, keys)


def build_industry_day_panel(events: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, int]]:
    if "industry" not in events:
        raise ValueError("missing event columns: ['industry']")
    has_industry = events.industry.fillna("").astype(str).ne("")
    audit = {
        "events": int(len(events)),
        "with_industry": int(has_industry.sum()),
        "missing_industry": int((~has_industry).sum()),
    }
    frame = _outcomes(events.loc[has_industry])
    keys = ["signal_date", "industry"]
    if "period" in frame:
        keys.append("period")
    return _aggregate(frame, keys), audit


def build_double5_panel(events: pd.DataFrame) -> pd.DataFrame:
    if "B" not in events:
        raise ValueError("missing event columns: ['B']")
    return _outcomes(events.loc[events.B.eq(True)]).reset_index(drop=True)


def attach_stratum_controls(events: pd.DataFrame) -> pd.DataFrame:
    """Attach outcome-blind same-date/context control means to B events."""
    required = {"B", "raw_hit", "industry", "volatility", "liquidity"}
    missing = required.difference(events.columns)
    if missing:
        raise ValueError(f"missing matching columns: {sorted(missing)}")
    frame = _outcomes(events).reset_index(drop=True)
    frame["industry"] = frame.industry.fillna("").astype(str)
    ready = (
        frame.industry.ne("")
        & pd.to_numeric(frame.volatility, errors="coerce").notna()
        & pd.to_numeric(frame.liquidity, errors="coerce").notna()
    )
    for column in ("volatility", "liquidity"):
        ranks = frame.loc[ready].groupby("signal_date", sort=False)[column].rank(
            method="average", pct=True
        )
        frame[column + "_bin"] = pd.Series(pd.NA, index=frame.index, dtype="Int64")
        frame.loc[ready, column + "_bin"] = np.minimum(
            (ranks * 3).astype(int), 2
        ).astype("int64")
    keys = ["signal_date", "industry", "volatility_bin", "liquidity_bin"]
    controls = frame.loc[ready & ~frame.raw_hit.eq(True)]
    stats = (
        controls.groupby(keys, sort=True, dropna=False)
        .agg(
            matched_control_count=("ts_code", "size"),
            matched_complete_mean=("complete", "mean"),
            matched_stress_mean=("stress", "mean"),
        )
        .reset_index()
    )
    targets = frame.loc[frame.B.eq(True)].copy()
    targets = targets.merge(stats, on=keys, how="left", validate="many_to_one")
    targets["matched_control_count"] = targets.matched_control_count.fillna(0).astype(int)
    targets["matched_complete_delta"] = targets.complete - targets.matched_complete_mean
    targets["matched_stress_delta"] = targets.stress - targets.matched_stress_mean
    return targets.reset_index(drop=True)
