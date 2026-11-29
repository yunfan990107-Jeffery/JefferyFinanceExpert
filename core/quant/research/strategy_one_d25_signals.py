"""Point-in-time trend-decay exit signals for Strategy One D25."""

from __future__ import annotations

import pandas as pd


EXIT_SIGNAL_CANDIDATES = (
    "peak_drawdown_4",
    "ma5_macd_bearish",
    "dif_decay_3",
    "distribution_cluster_2of5",
)

_REQUIRED_COLUMNS = {
    "ts_code",
    "trade_date",
    "continuous_open",
    "continuous_high",
    "continuous_low",
    "continuous_close",
    "volume_shares",
}


def _prepare_one_stock(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.copy()
    close = pd.to_numeric(result["continuous_close"], errors="coerce")
    high = pd.to_numeric(result["continuous_high"], errors="coerce")
    low = pd.to_numeric(result["continuous_low"], errors="coerce")
    volume = pd.to_numeric(result["volume_shares"], errors="coerce")

    result["__ma5"] = close.rolling(5, min_periods=5).mean()
    ema12 = close.ewm(span=12, adjust=False, min_periods=60).mean()
    ema26 = close.ewm(span=26, adjust=False, min_periods=60).mean()
    result["__dif"] = ema12 - ema26
    result["__dea"] = result["__dif"].ewm(
        span=9,
        adjust=False,
        min_periods=1,
    ).mean()
    result["__prior_volume5"] = volume.shift(1).rolling(
        5,
        min_periods=5,
    ).mean()
    result["__daily_return_pct"] = close.pct_change() * 100.0
    spread = high - low
    result["__close_location"] = (close - low).div(spread.where(spread.gt(0)))
    result["__distribution_day"] = (
        result["__daily_return_pct"].le(0.0)
        & volume.ge(result["__prior_volume5"] * 1.2)
        & result["__close_location"].le(0.5)
        & spread.gt(0.0)
    ).fillna(False)
    result["__distribution_count5"] = (
        result["__distribution_day"]
        .astype(int)
        .rolling(5, min_periods=5)
        .sum()
    )
    return result


def prepare_exit_signal_frame(bars: pd.DataFrame) -> pd.DataFrame:
    """Precompute D25 features independently for each stock."""

    missing = _REQUIRED_COLUMNS.difference(bars.columns)
    if missing:
        raise ValueError(f"missing D25 signal columns: {sorted(missing)}")
    if bars.empty:
        return bars.copy()
    ordered = bars.sort_values(["ts_code", "trade_date"], kind="mergesort")
    frames = [
        _prepare_one_stock(frame)
        for _, frame in ordered.groupby("ts_code", sort=False)
    ]
    return pd.concat(frames, ignore_index=True)


def signal_flags(
    frame: pd.DataFrame,
    entry_index: int,
    current_index: int,
) -> dict[str, bool]:
    """Evaluate all frozen signals with data available at ``current_index``."""

    if not 0 <= entry_index <= current_index < len(frame):
        raise IndexError("entry/current index outside D25 signal frame")
    entry_open = float(frame.iloc[entry_index]["continuous_open"])
    close = pd.to_numeric(frame["continuous_close"], errors="coerce")
    held_close = close.iloc[entry_index : current_index + 1]
    current_close = float(close.iloc[current_index])
    if entry_open <= 0 or held_close.isna().any() or pd.isna(current_close):
        return {name: False for name in EXIT_SIGNAL_CANDIDATES}
    peak_close = float(held_close.max())
    activated = peak_close >= entry_open * 1.08 - 1e-12
    profitable = current_close > entry_open
    if not activated or not profitable:
        return {name: False for name in EXIT_SIGNAL_CANDIDATES}

    current = frame.iloc[current_index]
    previous = frame.iloc[current_index - 1] if current_index > 0 else None
    ma_cross_values = (
        None if previous is None else previous.get("continuous_close"),
        None if previous is None else previous.get("__ma5"),
        current.get("continuous_close"),
        current.get("__ma5"),
        current.get("__dif"),
        current.get("__dea"),
    )
    ma5_macd = bool(
        not any(pd.isna(value) for value in ma_cross_values)
        and float(ma_cross_values[0]) >= float(ma_cross_values[1])
        and float(ma_cross_values[2]) < float(ma_cross_values[3])
        and float(ma_cross_values[4]) < float(ma_cross_values[5])
    )

    dif = pd.to_numeric(frame["__dif"], errors="coerce")
    dif_decay = False
    if current_index >= 4:
        momentum = dif.iloc[current_index - 2 : current_index + 1]
        recent_close = close.iloc[current_index - 4 : current_index + 1]
        dif_decay = bool(
            momentum.notna().all()
            and float(momentum.iloc[2]) < float(momentum.iloc[1])
            and float(momentum.iloc[1]) < float(momentum.iloc[0])
            and current_close <= float(recent_close.max()) * 0.98 + 1e-12
        )

    distribution_count = current.get("__distribution_count5")
    return {
        "peak_drawdown_4": current_close <= peak_close * 0.96 + 1e-12,
        "ma5_macd_bearish": ma5_macd,
        "dif_decay_3": dif_decay,
        "distribution_cluster_2of5": bool(
            not pd.isna(distribution_count) and float(distribution_count) >= 2.0
        ),
    }
