"""独立双上五 v2：当日放量真上穿 MA5 的短期反转事件。"""
from __future__ import annotations

from typing import Any, Mapping

import numpy as np
import pandas as pd

from core.quant.factors import scoring
from core.quant.factors.base import FactorDefinition, FactorOutputColumn, FactorParam
from core.quant.factors.registry import register


def _bool_result(value: pd.Series) -> pd.Series:
    return value.fillna(False).astype("boolean")


def _compute_double_up_five_v2(
    bars: pd.DataFrame,
    params: Mapping[str, Any],
) -> pd.DataFrame:
    ma_period = int(params["ma_period"])
    volume_period = int(params["volume_ma_period"])

    open_price = bars["continuous_open"].astype(float)
    high = bars["continuous_high"].astype(float)
    low = bars["continuous_low"].astype(float)
    close = bars["continuous_close"].astype(float)
    volume = bars["volume_shares"].astype(float)

    ma5 = close.rolling(ma_period, min_periods=ma_period).mean()
    previous_close_not_above = close.shift(1) <= ma5.shift(1)
    close_above = close > ma5
    crossed_today = previous_close_not_above & close_above

    volume_ma5_prior = volume.shift(1).rolling(
        volume_period,
        min_periods=volume_period,
    ).mean()
    volume_ratio = volume / volume_ma5_prior.replace(0.0, np.nan)
    volume_expansion = volume_ratio > float(params["min_volume_ratio"])

    bullish_candle = close > open_price
    break_previous_high = close > high.shift(1)
    candle_range = (high - low).replace(0.0, np.nan)
    close_location = (close - low) / candle_range
    upper_anchor = pd.concat([open_price, close], axis=1).max(axis=1)
    upper_shadow_ratio = (high - upper_anchor) / candle_range
    daily_return_pct = (close / close.shift(1) - 1.0) * 100.0
    distance_to_ma5_pct = (close / ma5 - 1.0) * 100.0

    entry_hit = (
        crossed_today.fillna(False)
        & volume_expansion.fillna(False)
        & bullish_candle.fillna(False)
        & break_previous_high.fillna(False)
        & close_location.ge(float(params["min_close_location"])).fillna(False)
        & upper_shadow_ratio.le(float(params["max_upper_shadow_ratio"])).fillna(False)
        & daily_return_pct.between(
            float(params["min_return_pct"]),
            float(params["max_return_pct"]),
            inclusive="both",
        ).fillna(False)
        & distance_to_ma5_pct.between(
            0.0,
            float(params["max_distance_to_ma5_pct"]),
            inclusive="right",
        ).fillna(False)
    )
    score = scoring.double_up_five_v2_score(
        volume_ratio=volume_ratio,
        close_location=close_location,
        upper_shadow_ratio=upper_shadow_ratio,
        distance_to_ma5_pct=distance_to_ma5_pct,
        daily_return_pct=daily_return_pct,
        break_previous_high=_bool_result(break_previous_high),
    )

    return pd.DataFrame(
        {
            "crossed_ma5_today": _bool_result(crossed_today),
            "previous_close_not_above_ma5": _bool_result(previous_close_not_above),
            "close_above_ma5": _bool_result(close_above),
            "ma5": ma5.astype(float),
            "volume_ma5_prior": volume_ma5_prior.astype(float),
            "volume_ratio_vs_prior_5": volume_ratio.astype(float),
            "volume_expansion": _bool_result(volume_expansion),
            "bullish_candle": _bool_result(bullish_candle),
            "break_previous_high": _bool_result(break_previous_high),
            "close_location_value": close_location.astype(float),
            "upper_shadow_ratio": upper_shadow_ratio.astype(float),
            "daily_return_pct": daily_return_pct.astype(float),
            "distance_to_ma5_pct": distance_to_ma5_pct.astype(float),
            "entry_hit": _bool_result(entry_hit),
            "score_0_100": score.astype(float),
        },
        index=bars.index,
    )


DOUBLE_UP_FIVE_V2 = FactorDefinition(
    name="price_volume.double_up_five",
    version="2.0.0",
    description="独立双上五 v2：当日放量真上穿 MA5 且反转 K 线质量合格",
    params=(
        FactorParam("ma_period", 5, "int", "价格均线周期"),
        FactorParam("volume_ma_period", 5, "int", "前置均量周期"),
        FactorParam("min_volume_ratio", 1.0, "number", "最小量比"),
        FactorParam("min_close_location", 0.70, "number", "最小收盘位置"),
        FactorParam("max_upper_shadow_ratio", 0.30, "number", "最大上影占比"),
        FactorParam("min_return_pct", 1.0, "number", "最小涨幅"),
        FactorParam("max_return_pct", 5.0, "number", "最大涨幅"),
        FactorParam(
            "max_distance_to_ma5_pct",
            3.0,
            "number",
            "最大 MA5 偏离",
        ),
    ),
    required_columns=(
        "continuous_open",
        "continuous_high",
        "continuous_low",
        "continuous_close",
        "volume_shares",
    ),
    min_lookback=6,
    output_columns=(
        FactorOutputColumn("crossed_ma5_today", "bool", "never"),
        FactorOutputColumn("previous_close_not_above_ma5", "bool", "never"),
        FactorOutputColumn("close_above_ma5", "bool", "never"),
        FactorOutputColumn("ma5", "float", "warmup"),
        FactorOutputColumn("volume_ma5_prior", "float", "warmup"),
        FactorOutputColumn("volume_ratio_vs_prior_5", "float", "warmup"),
        FactorOutputColumn("volume_expansion", "bool", "never"),
        FactorOutputColumn("bullish_candle", "bool", "never"),
        FactorOutputColumn("break_previous_high", "bool", "never"),
        FactorOutputColumn("close_location_value", "float", "missing_input"),
        FactorOutputColumn("upper_shadow_ratio", "float", "missing_input"),
        FactorOutputColumn("daily_return_pct", "float", "warmup"),
        FactorOutputColumn("distance_to_ma5_pct", "float", "warmup"),
        FactorOutputColumn("entry_hit", "bool", "never"),
        FactorOutputColumn("score_0_100", "float", "missing_input"),
    ),
    compute=_compute_double_up_five_v2,
)

register(DOUBLE_UP_FIVE_V2)
