"""Point-in-time industry context feature calculation."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from core.quant.errors import QuantError


@dataclass(frozen=True)
class IndustryContextSpec:
    """Configuration for Shenwan level-1 industry context v1."""

    version: str = "industry.sw_l1.v1"
    min_members: int = 5


BARS_REQUIRED_COLUMNS = {
    "ts_code",
    "trade_date",
    "continuous_close",
    "amount_yuan",
    "turnover_rate_f",
    "free_share",
    "is_tradable",
}
MEMBERSHIP_REQUIRED_COLUMNS = {"ts_code", "trade_date", "index_code"}
MARKET_RETURN_COLUMNS = {
    "market_return_5d_ew",
    "market_return_10d_ew",
    "market_return_20d_ew",
    "market_return_60d_ew",
}
FEATURE_COLUMNS = [
    "industry_daily_return_equal_weight",
    "industry_daily_return_float_weight",
    "industry_return_equal_weight_5d",
    "industry_return_float_weight_5d",
    "industry_excess_return_5d",
    "industry_return_equal_weight_10d",
    "industry_return_float_weight_10d",
    "industry_excess_return_10d",
    "industry_return_equal_weight_20d",
    "industry_return_float_weight_20d",
    "industry_excess_return_20d",
    "industry_return_equal_weight_60d",
    "industry_return_float_weight_60d",
    "industry_excess_return_60d",
    "industry_advancer_ratio",
    "industry_above_ma20_ratio",
    "industry_above_ma60_ratio",
    "industry_new_high_minus_low_ratio",
    "equal_weight_minus_float_weight_return",
    "industry_amount_share",
    "industry_amount_share_change_20d",
    "industry_median_turnover_rate_f",
    "industry_volume_up_breadth",
    "positive_excess_days_10d",
    "top_quintile_rank_days_10d",
    "industry_rank_stability_10d",
    "crowding_risk_label",
]


def compute_industry_state(
    bars: pd.DataFrame,
    membership: pd.DataFrame,
    market_state: pd.DataFrame,
    spec: IndustryContextSpec = IndustryContextSpec(),
) -> pd.DataFrame:
    """Compute deterministic point-in-time industry context features."""

    _require_columns(bars, BARS_REQUIRED_COLUMNS, "industry bars")
    _require_columns(membership, MEMBERSHIP_REQUIRED_COLUMNS, "industry membership")
    _require_market_columns(market_state)

    frame = bars.copy(deep=True)
    members = membership.copy(deep=True)
    market = market_state.copy(deep=True)

    frame["trade_date"] = pd.to_datetime(frame["trade_date"]).dt.normalize()
    members["trade_date"] = pd.to_datetime(members["trade_date"]).dt.normalize()
    market["trade_date"] = pd.to_datetime(market["trade_date"]).dt.normalize()
    frame["is_tradable"] = frame["is_tradable"].eq(True)
    frame = frame.sort_values(["ts_code", "trade_date"], kind="mergesort")
    members = members.sort_values(["ts_code", "trade_date"], kind="mergesort")
    market = market.sort_values("trade_date", kind="mergesort")

    stock_group = frame.groupby("ts_code", sort=False)
    frame["daily_return"] = stock_group["continuous_close"].pct_change(fill_method=None)
    frame["ma20"] = stock_group["continuous_close"].transform(lambda s: s.rolling(20, min_periods=20).mean())
    frame["ma60"] = stock_group["continuous_close"].transform(lambda s: s.rolling(60, min_periods=60).mean())
    frame["high20"] = stock_group["continuous_close"].transform(lambda s: s.rolling(20, min_periods=20).max())
    frame["low20"] = stock_group["continuous_close"].transform(lambda s: s.rolling(20, min_periods=20).min())
    frame["amount_prev"] = stock_group["amount_yuan"].shift(1)
    frame["float_mv"] = pd.to_numeric(frame["free_share"], errors="coerce") * pd.to_numeric(
        frame["continuous_close"],
        errors="coerce",
    )

    panel = frame.merge(members, on=["ts_code", "trade_date"], how="inner", validate="one_to_one")
    panel = panel[panel["index_code"].notna()].copy()
    if panel.empty:
        return _empty_result()

    valid_member = panel["is_tradable"] & panel["continuous_close"].notna()
    valid_return = valid_member & panel["daily_return"].notna()
    panel["weighted_return_numerator"] = np.where(
        valid_return & panel["float_mv"].notna() & (panel["float_mv"] > 0),
        panel["daily_return"] * panel["float_mv"],
        np.nan,
    )
    panel["weighted_return_denominator"] = np.where(
        valid_return & panel["float_mv"].notna() & (panel["float_mv"] > 0),
        panel["float_mv"],
        np.nan,
    )

    group_keys = ["index_code", "trade_date"]
    grouped = panel.groupby(group_keys, sort=True)
    daily = pd.DataFrame(index=grouped.size().index)
    daily["member_count"] = valid_member.groupby([panel["index_code"], panel["trade_date"]], sort=True).sum()
    daily["industry_daily_return_equal_weight"] = panel.loc[valid_return].groupby(group_keys, sort=True)[
        "daily_return"
    ].mean()
    daily["industry_daily_return_float_weight"] = (
        grouped["weighted_return_numerator"].sum(min_count=1)
        / grouped["weighted_return_denominator"].sum(min_count=1)
    )

    daily["industry_advancer_ratio"] = _group_ratio(panel, valid_return & (panel["daily_return"] > 0), valid_return)
    daily["industry_above_ma20_ratio"] = _group_ratio(
        panel,
        valid_member & panel["ma20"].notna() & (panel["continuous_close"] > panel["ma20"]),
        valid_member & panel["ma20"].notna(),
    )
    daily["industry_above_ma60_ratio"] = _group_ratio(
        panel,
        valid_member & panel["ma60"].notna() & (panel["continuous_close"] > panel["ma60"]),
        valid_member & panel["ma60"].notna(),
    )
    valid_high_low = valid_member & panel["high20"].notna() & panel["low20"].notna()
    highs = (valid_high_low & (panel["continuous_close"] >= panel["high20"])).groupby(
        [panel["index_code"], panel["trade_date"]],
        sort=True,
    ).sum()
    lows = (valid_high_low & (panel["continuous_close"] <= panel["low20"])).groupby(
        [panel["index_code"], panel["trade_date"]],
        sort=True,
    ).sum()
    high_low_den = (
        valid_high_low.groupby([panel["index_code"], panel["trade_date"]], sort=True)
        .sum()
        .replace(0, np.nan)
    )
    daily["industry_new_high_minus_low_ratio"] = (highs - lows) / high_low_den
    daily["equal_weight_minus_float_weight_return"] = (
        daily["industry_daily_return_equal_weight"] - daily["industry_daily_return_float_weight"]
    )

    valid_amount = valid_member & panel["amount_yuan"].notna()
    industry_amount = panel.loc[valid_amount].groupby(group_keys, sort=True)["amount_yuan"].sum()
    market_amount = panel.loc[valid_amount].groupby("trade_date", sort=True)["amount_yuan"].sum()
    daily["industry_amount_share"] = industry_amount / daily.index.get_level_values("trade_date").map(market_amount)
    daily["industry_amount_share_change_20d"] = daily.groupby(level=0, sort=False)["industry_amount_share"].pct_change(
        20,
        fill_method=None,
    )
    daily["industry_median_turnover_rate_f"] = panel.loc[
        valid_member & panel["turnover_rate_f"].notna()
    ].groupby(group_keys, sort=True)["turnover_rate_f"].median()
    daily["industry_volume_up_breadth"] = _group_ratio(
        panel,
        valid_member
        & panel["amount_yuan"].notna()
        & panel["amount_prev"].notna()
        & (panel["amount_yuan"] > panel["amount_prev"]),
        valid_member & panel["amount_yuan"].notna() & panel["amount_prev"].notna(),
    )

    daily = daily.reset_index().sort_values(["index_code", "trade_date"], kind="mergesort")
    daily = _add_compounded_returns(daily, market)
    daily = _add_relative_persistence(daily, market)
    daily["crowding_risk_label"] = _crowding_labels(daily)

    daily["quality_status"] = np.where(
        daily["member_count"] >= spec.min_members,
        "ok",
        "insufficient_members",
    )
    insufficient = daily["quality_status"] == "insufficient_members"
    for column in FEATURE_COLUMNS:
        daily.loc[insufficient, column] = np.nan
    daily.loc[insufficient, "crowding_risk_label"] = pd.NA

    ordered = ["index_code", "trade_date", "member_count", "quality_status", *FEATURE_COLUMNS]
    return daily[ordered].sort_values(["index_code", "trade_date"], kind="mergesort").reset_index(drop=True)


def _require_columns(frame: pd.DataFrame, required: set[str], label: str) -> None:
    missing = sorted(required.difference(frame.columns))
    if missing:
        raise QuantError(f"{label} missing required columns: {missing}")


def _require_market_columns(market_state: pd.DataFrame) -> None:
    if "trade_date" not in market_state.columns:
        raise QuantError("industry market_state missing required columns: ['trade_date']")
    if "market_index_ew" in market_state.columns:
        return
    missing_returns = sorted(MARKET_RETURN_COLUMNS.difference(market_state.columns))
    if missing_returns:
        raise QuantError(
            "industry market_state missing market_index_ew or required market return columns: "
            f"{missing_returns}"
        )


def _empty_result() -> pd.DataFrame:
    return pd.DataFrame(columns=["index_code", "trade_date", "member_count", "quality_status", *FEATURE_COLUMNS])


def _group_ratio(panel: pd.DataFrame, numerator_mask: pd.Series, denominator_mask: pd.Series) -> pd.Series:
    keys = [panel["index_code"], panel["trade_date"]]
    numerator = numerator_mask.groupby(keys, sort=True).sum()
    denominator = denominator_mask.groupby(keys, sort=True).sum().replace(0, np.nan)
    return numerator / denominator


def _compound_from_daily(series: pd.Series, window: int) -> pd.Series:
    return (1.0 + series).rolling(window, min_periods=window).apply(np.prod, raw=True) - 1.0


def _add_compounded_returns(daily: pd.DataFrame, market: pd.DataFrame) -> pd.DataFrame:
    out = daily.copy()
    market_by_date = market.drop_duplicates("trade_date", keep="last").set_index("trade_date")
    for window in (5, 10, 20, 60):
        out[f"industry_return_equal_weight_{window}d"] = out.groupby("index_code", sort=False)[
            "industry_daily_return_equal_weight"
        ].transform(lambda s, w=window: _compound_from_daily(s, w))
        out[f"industry_return_float_weight_{window}d"] = out.groupby("index_code", sort=False)[
            "industry_daily_return_float_weight"
        ].transform(lambda s, w=window: _compound_from_daily(s, w))
        baseline = out["trade_date"].map(_market_window_return(market_by_date, window))
        out[f"industry_excess_return_{window}d"] = out[f"industry_return_equal_weight_{window}d"] - baseline
    return out


def _market_window_return(market_by_date: pd.DataFrame, window: int) -> pd.Series:
    column = f"market_return_{window}d_ew"
    if column in market_by_date.columns:
        return market_by_date[column]
    return market_by_date["market_index_ew"].pct_change(window, fill_method=None)


def _market_daily_return(market: pd.DataFrame) -> pd.Series:
    market_by_date = market.drop_duplicates("trade_date", keep="last").set_index("trade_date")
    if "market_daily_return_ew" in market_by_date.columns:
        return market_by_date["market_daily_return_ew"]
    if "market_index_ew" in market_by_date.columns:
        return market_by_date["market_index_ew"].pct_change(fill_method=None)
    return pd.Series(np.nan, index=market_by_date.index, dtype="float64")


def _add_relative_persistence(daily: pd.DataFrame, market: pd.DataFrame) -> pd.DataFrame:
    out = daily.copy()
    market_daily_return = _market_daily_return(market)
    out["daily_excess_return"] = out["industry_daily_return_equal_weight"] - out["trade_date"].map(
        market_daily_return
    )
    out["relative_rank_pct"] = out.groupby("trade_date", sort=False)["industry_return_equal_weight_5d"].rank(
        method="average",
        pct=True,
    )
    out["positive_excess_days_10d"] = out.groupby("index_code", sort=False)["daily_excess_return"].transform(
        lambda s: _rolling_true_count(s, threshold=0.0, inclusive=False)
    )
    out["top_quintile_rank_days_10d"] = out.groupby("index_code", sort=False)["relative_rank_pct"].transform(
        lambda s: _rolling_true_count(s, threshold=0.8, inclusive=True)
    )
    rank_std = out.groupby("index_code", sort=False)["relative_rank_pct"].transform(
        lambda s: s.rolling(10, min_periods=2).std()
    )
    out["industry_rank_stability_10d"] = (1.0 - rank_std).clip(0.0, 1.0)
    return out.drop(columns=["daily_excess_return", "relative_rank_pct"])


def _rolling_true_count(series: pd.Series, *, threshold: float, inclusive: bool) -> pd.Series:
    values = pd.to_numeric(series, errors="coerce")
    flags = pd.Series(np.nan, index=series.index, dtype="float64")
    if inclusive:
        flags.loc[values.notna()] = (values.loc[values.notna()] >= threshold).astype(float)
    else:
        flags.loc[values.notna()] = (values.loc[values.notna()] > threshold).astype(float)
    return flags.rolling(10, min_periods=1).sum()


def _crowding_labels(daily: pd.DataFrame) -> pd.Series:
    rel_threshold = daily.groupby("trade_date", sort=False)["industry_return_equal_weight_20d"].transform(
        lambda s: s.quantile(0.8)
    )
    amount_threshold = daily.groupby("trade_date", sort=False)["industry_amount_share"].transform(
        lambda s: s.quantile(0.8)
    )
    breadth_roll = daily.groupby("index_code", sort=False)["industry_advancer_ratio"].transform(
        lambda s: s.rolling(5, min_periods=2).mean()
    )
    elevated = (
        daily["industry_return_equal_weight_20d"].notna()
        & (daily["industry_return_equal_weight_20d"] >= rel_threshold)
        & (daily["industry_amount_share"] >= amount_threshold)
        & (daily["industry_advancer_ratio"] < breadth_roll)
    )
    return pd.Series(np.where(elevated, "elevated_crowding_risk", "normal"), index=daily.index)
