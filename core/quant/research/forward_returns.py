"""Pure forward-return labels and statistics for entry-signal research.

Future prices produced here are labels only.  They are never joined back into
factor inputs, which keeps signal calculation and outcome measurement separate.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import numpy as np
import pandas as pd

from core.quant.analytics.metrics import _wilson_lower_bound


HORIZONS = (1, 2, 3, 5, 10, 20)
PRICE_BASES = ("signal_close", "next_open")
EVENT_COLUMNS = (
    "event_id",
    "ts_code",
    "signal_date",
    "stock_trade_position",
    "signal_score",
    "price_basis",
    "horizon",
    "entry_date",
    "entry_price",
    "target_date",
    "target_close",
    "return_pct",
    "mfe_pct",
    "mae_pct",
    "first_touch_3pct",
)


def _required_columns(signal_column: str) -> tuple[str, ...]:
    return (
        "ts_code",
        "trade_date",
        "continuous_open",
        "continuous_high",
        "continuous_low",
        "continuous_close",
        "is_tradable",
        "is_entry_eligible",
        signal_column,
    )


def _validate_columns(frame: pd.DataFrame, columns: Iterable[str]) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"missing forward-return columns: {missing}")


def build_forward_events(
    bars: pd.DataFrame,
    *,
    signal_column: str,
    score_column: str | None = None,
    horizons: tuple[int, ...] = HORIZONS,
    price_bases: tuple[str, ...] = PRICE_BASES,
    metadata_columns: tuple[str, ...] = (),
) -> pd.DataFrame:
    """Return one label row per signal, price basis and complete horizon.

    A horizon of one means the close of the first eligible trading bar after
    the signal.  For ``next_open`` that same bar supplies the entry open; for
    ``signal_close`` the signal bar supplies the base close.
    """
    _validate_columns(bars, _required_columns(signal_column))
    if score_column is not None:
        _validate_columns(bars, (score_column,))
    _validate_columns(bars, metadata_columns)
    normalized_horizons = tuple(sorted({int(value) for value in horizons}))
    if not normalized_horizons or normalized_horizons[0] < 1:
        raise ValueError("horizons must contain positive integers")
    normalized_bases = tuple(dict.fromkeys(price_bases))
    if not normalized_bases or not set(normalized_bases).issubset(PRICE_BASES):
        raise ValueError(f"price_bases must be selected from {PRICE_BASES}")
    collisions = set(metadata_columns).intersection(EVENT_COLUMNS)
    if collisions:
        raise ValueError(f"metadata columns collide with event columns: {collisions}")

    ordered = bars.sort_values(["ts_code", "trade_date"], kind="stable").reset_index(
        drop=True
    )
    output: list[pd.DataFrame] = []
    for ts_code, group in ordered.groupby("ts_code", sort=False, observed=True):
        group = group.reset_index(drop=True)
        opens = pd.to_numeric(group["continuous_open"], errors="coerce").to_numpy(
            dtype=float
        )
        highs = pd.to_numeric(group["continuous_high"], errors="coerce").to_numpy(
            dtype=float
        )
        lows = pd.to_numeric(group["continuous_low"], errors="coerce").to_numpy(
            dtype=float
        )
        closes = pd.to_numeric(group["continuous_close"], errors="coerce").to_numpy(
            dtype=float
        )
        tradable = group["is_tradable"].fillna(False).astype(bool).to_numpy()
        eligible = group["is_entry_eligible"].fillna(False).astype(bool).to_numpy()
        usable = (
            tradable
            & eligible
            & np.isfinite(opens)
            & np.isfinite(highs)
            & np.isfinite(lows)
            & np.isfinite(closes)
        )
        usable_positions = np.flatnonzero(usable)
        if len(usable_positions) < 2:
            continue
        usable_group = group.iloc[usable_positions].reset_index(drop=True)
        opens = opens[usable_positions]
        highs = highs[usable_positions]
        lows = lows[usable_positions]
        closes = closes[usable_positions]
        signal_mask = (
            usable_group[signal_column].fillna(False).astype(bool).to_numpy()
        )
        signal_ranks = np.flatnonzero(signal_mask)
        if len(signal_ranks) == 0:
            continue
        dates = usable_group["trade_date"].to_numpy(dtype=object)
        scores = (
            pd.to_numeric(usable_group[score_column], errors="coerce").to_numpy(
                dtype=float
            )
            if score_column is not None
            else np.full(len(usable_group), np.nan)
        )
        metadata = {
            column: usable_group[column].to_numpy(dtype=object)
            for column in metadata_columns
        }

        for horizon in normalized_horizons:
            selected = signal_ranks[signal_ranks + horizon < len(usable_group)]
            if len(selected) == 0:
                continue
            target_ranks = selected + horizon
            high_windows = np.lib.stride_tricks.sliding_window_view(
                highs[1:], horizon
            )[selected]
            low_windows = np.lib.stride_tricks.sliding_window_view(
                lows[1:], horizon
            )[selected]
            target_closes = closes[target_ranks]
            for price_basis in normalized_bases:
                if price_basis == "signal_close":
                    entry_ranks = selected
                    entry_prices = closes[selected]
                else:
                    entry_ranks = selected + 1
                    entry_prices = opens[entry_ranks]
                finite = np.isfinite(entry_prices) & (entry_prices > 0.0)
                if not finite.any():
                    continue
                selected_valid = selected[finite]
                target_ranks_valid = target_ranks[finite]
                entry_ranks_valid = entry_ranks[finite]
                bases = entry_prices[finite]
                path_highs = high_windows[finite]
                path_lows = low_windows[finite]
                profit_hits = path_highs >= bases[:, None] * 1.03
                loss_hits = path_lows <= bases[:, None] * 0.97
                profit_any = profit_hits.any(axis=1)
                loss_any = loss_hits.any(axis=1)
                profit_first = np.where(profit_any, profit_hits.argmax(axis=1), horizon)
                loss_first = np.where(loss_any, loss_hits.argmax(axis=1), horizon)
                touch = np.full(len(bases), "neither", dtype=object)
                touch[profit_first < loss_first] = "profit_first"
                touch[loss_first < profit_first] = "loss_first"
                touch[
                    (profit_first == loss_first)
                    & profit_any
                    & loss_any
                ] = "ambiguous_same_bar"
                score_values = scores[selected_valid]
                data: dict[str, Any] = {
                    "event_id": [
                        f"{ts_code}:{value}" for value in dates[selected_valid]
                    ],
                    "ts_code": np.repeat(str(ts_code), len(bases)),
                    "signal_date": dates[selected_valid],
                    "stock_trade_position": selected_valid,
                    "signal_score": np.where(
                        np.isfinite(score_values), score_values, np.nan
                    ),
                    "price_basis": np.repeat(price_basis, len(bases)),
                    "horizon": np.repeat(horizon, len(bases)),
                    "entry_date": dates[entry_ranks_valid],
                    "entry_price": bases,
                    "target_date": dates[target_ranks_valid],
                    "target_close": target_closes[finite],
                    "return_pct": (target_closes[finite] / bases - 1.0) * 100.0,
                    "mfe_pct": (path_highs.max(axis=1) / bases - 1.0) * 100.0,
                    "mae_pct": (path_lows.min(axis=1) / bases - 1.0) * 100.0,
                    "first_touch_3pct": touch,
                }
                for column, values in metadata.items():
                    data[column] = values[selected_valid]
                output.append(pd.DataFrame(data))
    columns = [*EVENT_COLUMNS, *metadata_columns]
    if not output:
        return pd.DataFrame(columns=columns)
    return pd.concat(output, ignore_index=True).loc[:, columns]


def mark_independent_events(
    signal_rows: pd.DataFrame,
    *,
    cooldown_trading_days: int = 20,
) -> pd.Series:
    """Mark signals separated by at least the requested stock trading days."""
    if cooldown_trading_days < 1:
        raise ValueError("cooldown_trading_days must be positive")
    _validate_columns(
        signal_rows, ("ts_code", "signal_date", "stock_trade_position")
    )
    result = pd.Series(False, index=signal_rows.index, dtype=bool)
    working = signal_rows.assign(source_index=signal_rows.index).sort_values(
        ["ts_code", "stock_trade_position", "signal_date"], kind="stable"
    )
    for _, group in working.groupby("ts_code", sort=False, observed=True):
        last_kept: int | None = None
        for row in group.itertuples(index=False):
            position = int(row.stock_trade_position)
            if last_kept is None or position - last_kept >= cooldown_trading_days:
                result.loc[row.source_index] = True
                last_kept = position
    return result


def _optional_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if np.isfinite(number) else None


def summarize_event_group(rows: pd.DataFrame) -> dict[str, Any]:
    """Summarize gross return labels with robust distribution statistics."""
    returns = pd.to_numeric(rows.get("return_pct"), errors="coerce").dropna()
    count = int(len(returns))
    if count == 0:
        return {
            "observation_count": 0,
            "win_rate": None,
            "win_rate_lower_bound": None,
            "average_return_pct": None,
            "median_return_pct": None,
            "return_q25_pct": None,
            "return_q75_pct": None,
            "profit_factor": None,
            "average_mfe_pct": None,
            "average_mae_pct": None,
            "profit_first_rate": None,
            "loss_first_rate": None,
            "ambiguous_rate": None,
            "neither_rate": None,
        }
    wins = int((returns > 0.0).sum())
    gross_profit = float(returns.loc[returns > 0.0].sum())
    gross_loss = abs(float(returns.loc[returns < 0.0].sum()))
    touches = rows.get(
        "first_touch_3pct", pd.Series(index=rows.index, dtype="object")
    )
    mfe = pd.to_numeric(
        rows.get("mfe_pct", pd.Series(index=rows.index, dtype=float)),
        errors="coerce",
    )
    mae = pd.to_numeric(
        rows.get("mae_pct", pd.Series(index=rows.index, dtype=float)),
        errors="coerce",
    )
    return {
        "observation_count": count,
        "win_rate": wins / count,
        "win_rate_lower_bound": _wilson_lower_bound(wins, count),
        "average_return_pct": float(returns.mean()),
        "median_return_pct": float(returns.median()),
        "return_q25_pct": float(returns.quantile(0.25)),
        "return_q75_pct": float(returns.quantile(0.75)),
        "profit_factor": gross_profit / gross_loss if gross_loss > 0.0 else None,
        "average_mfe_pct": _optional_float(mfe.mean()),
        "average_mae_pct": _optional_float(mae.mean()),
        "profit_first_rate": float((touches == "profit_first").sum()) / count,
        "loss_first_rate": float((touches == "loss_first").sum()) / count,
        "ambiguous_rate": float((touches == "ambiguous_same_bar").sum()) / count,
        "neither_rate": float((touches == "neither").sum()) / count,
    }


def passes_forward_gate(row: dict[str, Any]) -> bool:
    """Apply the predeclared strict gate to independent OOS observations."""
    average = _optional_float(row.get("average_return_pct"))
    profit_factor = _optional_float(row.get("profit_factor"))
    win_rate = _optional_float(row.get("win_rate"))
    observations = _optional_float(row.get("observation_count"))
    return bool(
        row.get("sample_period") == "out_of_sample"
        and row.get("event_view") == "independent"
        and average is not None
        and average > 0.0
        and profit_factor is not None
        and profit_factor >= 1.10
        and win_rate is not None
        and win_rate >= 0.45
        and observations is not None
        and observations >= 100
    )
