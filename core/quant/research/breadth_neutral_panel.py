"""Point-in-time breadth gates and matched excess targets for D4."""
from __future__ import annotations

import numpy as np
import pandas as pd

from core.quant.research.breadth_neutral_catalog import BREADTH_TAIL


def _require(frame: pd.DataFrame, columns: set[str]) -> None:
    missing = columns.difference(frame.columns)
    if missing:
        raise ValueError(f"missing columns: {sorted(missing)}")


def frozen_training_quantile(
    frame: pd.DataFrame,
    column: str,
    *,
    test_year: int,
    quantile: float,
    date_column: str = "signal_date",
) -> float:
    _require(frame, {date_column, column})
    dates = pd.to_datetime(frame[date_column])
    training = frame.loc[dates.dt.year.lt(test_year), [date_column, column]].copy()
    training[date_column] = pd.to_datetime(training[date_column])
    conflicting = training.groupby(date_column)[column].nunique(dropna=True).gt(1)
    if conflicting.any():
        raise ValueError(f"{column} must be unique within each market date")
    values = pd.to_numeric(
        training.drop_duplicates(date_column)[column], errors="coerce"
    ).dropna()
    if values.empty:
        raise ValueError("no completed prior-year values for frozen quantile")
    if not 0 < quantile < 1:
        raise ValueError("quantile must lie in the open unit interval")
    return float(values.quantile(quantile))


def attach_frozen_breadth_gate(
    frame: pd.DataFrame,
    *,
    test_year: int,
    quantile: float = BREADTH_TAIL,
) -> pd.DataFrame:
    threshold = frozen_training_quantile(
        frame, "advancer_ratio", test_year=test_year, quantile=quantile
    )
    dates = pd.to_datetime(frame["signal_date"])
    result = frame.loc[dates.dt.year.eq(test_year)].copy()
    result["signal_date"] = pd.to_datetime(result["signal_date"])
    result["breadth_threshold"] = threshold
    result["breadth_gate"] = pd.to_numeric(
        result["advancer_ratio"], errors="coerce"
    ).ge(threshold)
    return result.reset_index(drop=True)


def _date_tercile(frame: pd.DataFrame, column: str) -> pd.Series:
    values = pd.to_numeric(frame[column], errors="coerce")
    ranks = values.groupby(pd.to_datetime(frame["signal_date"])).rank(
        pct=True, method="average"
    )
    return pd.Series(np.ceil(ranks * 3).clip(1, 3), index=frame.index, dtype="Int64")


def attach_contemporaneous_strata(frame: pd.DataFrame) -> pd.DataFrame:
    _require(frame, {"signal_date", "ts_code", "total_mv", "liquidity"})
    result = frame.copy()
    result["signal_date"] = pd.to_datetime(result["signal_date"])
    if result[["signal_date", "ts_code"]].duplicated().any():
        raise ValueError("universe must be unique by signal_date and ts_code")
    result["size_tercile"] = _date_tercile(result, "total_mv")
    result["liquidity_tercile"] = _date_tercile(result, "liquidity")
    return result


def matched_control_target(signals: pd.DataFrame, universe: pd.DataFrame) -> pd.DataFrame:
    signal_columns = {"signal_date", "ts_code", "industry", "complete"}
    universe_columns = signal_columns | {"total_mv", "liquidity", "is_signal"}
    _require(signals, signal_columns)
    _require(universe, universe_columns)
    stratified = attach_contemporaneous_strata(universe)
    lookup = stratified[[
        "signal_date", "ts_code", "size_tercile", "liquidity_tercile",
    ]]
    result = signals.copy()
    result["signal_date"] = pd.to_datetime(result["signal_date"])
    result = result.merge(
        lookup, on=["signal_date", "ts_code"], how="left", validate="one_to_one"
    )
    keys = ["signal_date", "industry", "size_tercile", "liquidity_tercile"]
    controls = stratified.loc[~stratified["is_signal"].fillna(False).astype(bool)].copy()
    controls["complete"] = pd.to_numeric(controls["complete"], errors="coerce")
    aggregates = controls.groupby(keys, observed=True)["complete"].agg(
        matched_control_mean="mean", matched_control_count="count"
    ).reset_index()
    result = result.merge(aggregates, on=keys, how="left", validate="many_to_one")
    result["matched_control_count"] = result["matched_control_count"].fillna(0).astype(int)
    result["matched_excess"] = (
        pd.to_numeric(result["complete"], errors="coerce")
        - result["matched_control_mean"]
    )
    return result
