"""Daily equal-weighted market context feature calculation."""

from __future__ import annotations

import numpy as np
import pandas as pd

from core.quant.context.models import MarketContextSpec
from core.quant.context.standardize import trailing_percentile
from core.quant.errors import QuantError


REQUIRED_COLUMNS = {
    "ts_code",
    "trade_date",
    "continuous_close",
    "amount_yuan",
    "turnover_rate_f",
    "is_tradable",
    "down_limit",
    "close",
}

RAW_FEATURE_COLUMNS = [
    "market_daily_return_ew",
    "market_index_ew",
    "market_return_20d_ew",
    "market_return_60d_ew",
    "market_distance_ma20",
    "market_ma20_slope_5d",
    "advancer_ratio",
    "above_ma20_ratio",
    "above_ma60_ratio",
    "new_high_20d_minus_new_low_20d_ratio",
    "total_amount_yuan",
    "amount_5d_mean",
    "amount_20d_mean",
    "amount_ratio_5d_20d",
    "median_turnover_rate_f",
    "daily_amihud",
    "amihud_20d",
    "realized_volatility_20d",
    "downside_volatility_20d",
    "large_decline_ratio",
    "limit_down_ratio",
    "cross_sectional_dispersion",
]


def compute_market_state(
    bars: pd.DataFrame,
    spec: MarketContextSpec = MarketContextSpec(),
) -> pd.DataFrame:
    """Compute deterministic daily market context features from stock bars."""

    _require_columns(bars)
    frame = bars.copy(deep=True).sort_values(
        ["ts_code", "trade_date"],
        kind="mergesort",
    )
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    frame["is_tradable"] = frame["is_tradable"].eq(True)

    grouped = frame.groupby("ts_code", sort=False)
    frame["daily_return"] = grouped["continuous_close"].pct_change(fill_method=None)
    frame["stock_ma20"] = grouped["continuous_close"].transform(
        lambda s: s.rolling(20, min_periods=20).mean()
    )
    frame["stock_ma60"] = grouped["continuous_close"].transform(
        lambda s: s.rolling(60, min_periods=60).mean()
    )
    frame["stock_high20"] = grouped["continuous_close"].transform(
        lambda s: s.rolling(20, min_periods=20).max()
    )
    frame["stock_low20"] = grouped["continuous_close"].transform(
        lambda s: s.rolling(20, min_periods=20).min()
    )

    dates = pd.Index(sorted(frame["trade_date"].dropna().unique()), name="trade_date")
    daily = pd.DataFrame(index=dates)
    daily["member_count"] = _daily_count(
        frame,
        frame["is_tradable"] & frame["continuous_close"].notna(),
    )

    valid_return = frame["is_tradable"] & frame["daily_return"].notna()
    daily["market_daily_return_ew"] = _daily_mean(frame, valid_return, "daily_return")
    daily["market_index_ew"] = (1.0 + daily["market_daily_return_ew"].fillna(0.0)).cumprod()
    daily["market_return_20d_ew"] = daily["market_index_ew"].pct_change(20, fill_method=None)
    daily["market_return_60d_ew"] = daily["market_index_ew"].pct_change(60, fill_method=None)
    market_ma20 = daily["market_index_ew"].rolling(20, min_periods=20).mean()
    daily["market_distance_ma20"] = daily["market_index_ew"] / market_ma20 - 1.0
    daily["market_ma20_slope_5d"] = market_ma20.pct_change(5, fill_method=None)

    daily["advancer_ratio"] = _daily_ratio(
        frame,
        valid_return & (frame["daily_return"] > 0),
        valid_return,
    )
    valid_ma20 = (
        frame["is_tradable"]
        & frame["continuous_close"].notna()
        & frame["stock_ma20"].notna()
    )
    valid_ma60 = (
        frame["is_tradable"]
        & frame["continuous_close"].notna()
        & frame["stock_ma60"].notna()
    )
    daily["above_ma20_ratio"] = _daily_ratio(
        frame,
        valid_ma20 & (frame["continuous_close"] > frame["stock_ma20"]),
        valid_ma20,
    )
    daily["above_ma60_ratio"] = _daily_ratio(
        frame,
        valid_ma60 & (frame["continuous_close"] > frame["stock_ma60"]),
        valid_ma60,
    )

    valid_high_low = (
        frame["is_tradable"]
        & frame["continuous_close"].notna()
        & frame["stock_high20"].notna()
        & frame["stock_low20"].notna()
    )
    new_high = valid_high_low & (frame["continuous_close"] >= frame["stock_high20"])
    new_low = valid_high_low & (frame["continuous_close"] <= frame["stock_low20"])
    daily["new_high_20d_minus_new_low_20d_ratio"] = (
        (_daily_count(frame, new_high) - _daily_count(frame, new_low))
        / _daily_count(frame, valid_high_low).replace(0, np.nan)
    )

    valid_amount = frame["is_tradable"] & frame["amount_yuan"].notna()
    daily_amount = _daily_sum(frame, valid_amount, "amount_yuan")
    daily["total_amount_yuan"] = daily_amount
    daily["amount_5d_mean"] = daily["total_amount_yuan"].rolling(5, min_periods=5).mean()
    daily["amount_20d_mean"] = daily["total_amount_yuan"].rolling(20, min_periods=20).mean()
    daily["amount_ratio_5d_20d"] = daily["amount_5d_mean"] / daily["amount_20d_mean"]
    daily["median_turnover_rate_f"] = _daily_median(
        frame,
        frame["is_tradable"] & frame["turnover_rate_f"].notna(),
        "turnover_rate_f",
    )

    valid_amihud = valid_return & frame["amount_yuan"].notna() & (frame["amount_yuan"] > 0)
    frame["amihud_value"] = np.nan
    frame.loc[valid_amihud, "amihud_value"] = (
        frame.loc[valid_amihud, "daily_return"].abs()
        / frame.loc[valid_amihud, "amount_yuan"]
    )
    daily["daily_amihud"] = _daily_median(frame, valid_amihud, "amihud_value")
    daily["amihud_20d"] = daily["daily_amihud"].rolling(20, min_periods=20).mean()

    daily["realized_volatility_20d"] = (
        daily["market_daily_return_ew"].rolling(20, min_periods=20).std()
        * np.sqrt(spec.annualization)
    )
    downside_squared = daily["market_daily_return_ew"].clip(upper=0.0).pow(2)
    daily["downside_volatility_20d"] = (
        np.sqrt(downside_squared.rolling(20, min_periods=20).mean())
        * np.sqrt(spec.annualization)
    )

    large_decline_threshold = spec.decline_threshold_pct / 100.0
    daily["large_decline_ratio"] = _daily_ratio(
        frame,
        valid_return & (frame["daily_return"] <= large_decline_threshold),
        valid_return,
    )
    valid_limit_down = (
        frame["is_tradable"]
        & frame["close"].notna()
        & frame["down_limit"].notna()
        & (frame["down_limit"] > 0)
    )
    daily["limit_down_ratio"] = _daily_ratio(
        frame,
        valid_limit_down & (frame["close"] <= frame["down_limit"] * (1.0 + 1e-8)),
        valid_limit_down,
    )
    daily["cross_sectional_dispersion"] = _daily_std(frame, valid_return, "daily_return")

    daily["quality_status"] = np.where(
        daily["member_count"] >= spec.min_members,
        "ok",
        "insufficient_members",
    )
    result = daily.reset_index()
    suffix = f"_pct_{spec.percentile_window}d"
    for column in RAW_FEATURE_COLUMNS:
        result[f"{column}{suffix}"] = trailing_percentile(
            result[column],
            window=spec.percentile_window,
            min_periods=spec.percentile_min_periods,
        )

    ordered = ["trade_date", "member_count", "quality_status"]
    ordered.extend(RAW_FEATURE_COLUMNS)
    ordered.extend(f"{column}{suffix}" for column in RAW_FEATURE_COLUMNS)
    return result[ordered]


def compute_market_context(
    bars: pd.DataFrame,
    spec: MarketContextSpec = MarketContextSpec(),
) -> pd.DataFrame:
    """Backward-compatible alias for :func:`compute_market_state`."""

    return compute_market_state(bars, spec)


def _require_columns(bars: pd.DataFrame) -> None:
    missing = sorted(REQUIRED_COLUMNS.difference(bars.columns))
    if missing:
        raise QuantError(f"market context bars missing required columns: {missing}")


def _daily_count(frame: pd.DataFrame, mask: pd.Series) -> pd.Series:
    return mask.groupby(frame["trade_date"], sort=True).sum()


def _daily_sum(frame: pd.DataFrame, mask: pd.Series, column: str) -> pd.Series:
    return frame.loc[mask].groupby("trade_date", sort=True)[column].sum()


def _daily_mean(frame: pd.DataFrame, mask: pd.Series, column: str) -> pd.Series:
    return frame.loc[mask].groupby("trade_date", sort=True)[column].mean()


def _daily_median(frame: pd.DataFrame, mask: pd.Series, column: str) -> pd.Series:
    return frame.loc[mask].groupby("trade_date", sort=True)[column].median()


def _daily_std(frame: pd.DataFrame, mask: pd.Series, column: str) -> pd.Series:
    return frame.loc[mask].groupby("trade_date", sort=True)[column].std()


def _daily_ratio(
    frame: pd.DataFrame,
    numerator_mask: pd.Series,
    denominator_mask: pd.Series,
) -> pd.Series:
    numerator = _daily_count(frame, numerator_mask)
    denominator = _daily_count(frame, denominator_mask).replace(0, np.nan)
    return numerator / denominator
