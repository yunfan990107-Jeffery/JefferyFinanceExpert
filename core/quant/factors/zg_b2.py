"""严格 B2 v1：趋势、动量、量能、影线与此前三日 B1 共振。"""
from __future__ import annotations

from typing import Any, Mapping

import numpy as np
import pandas as pd

from core.quant.factors.base import (
    FactorDefinition,
    FactorOutputColumn,
    FactorParam,
    resolve_params,
)
from core.quant.factors.registry import register
from core.quant.factors.zg_b1_v2 import B1_V2, _compute_b1_v2


def _compute_b2(
    bars: pd.DataFrame,
    params: Mapping[str, Any],
) -> pd.DataFrame:
    b1 = _compute_b1_v2(bars, resolve_params(B1_V2, None))
    open_price = bars["open"].astype(float)
    high = bars["high"].astype(float)
    low = bars["low"].astype(float)
    close = bars["close"].astype(float)
    pre_close = bars["pre_close"].astype(float)
    volume = bars["volume_shares"].astype(float)

    white_above_yellow = b1["white_above_yellow"].astype("boolean")
    j_value = b1["j_value"].astype(float)
    j_below_55 = (j_value < float(params["j_threshold"])).astype("boolean")

    daily_return_pct = (close / pre_close - 1.0) * 100.0
    rise_at_least_4 = (
        daily_return_pct + 1e-9 >= float(params["rise_threshold_pct"])
    ).astype("boolean")

    volume_period = int(params["volume_ma_period"])
    prior_volume_average = volume.shift(1).rolling(
        volume_period,
        min_periods=volume_period,
    ).mean()
    volume_ratio = volume / prior_volume_average.replace(0.0, np.nan)
    volume_expansion = (
        volume_ratio + 1e-9 >= float(params["volume_ratio_threshold"])
    ).astype("boolean")

    candle_range = (high - low).replace(0.0, np.nan)
    upper_anchor = pd.concat([open_price, close], axis=1).max(axis=1)
    upper_shadow_ratio = (high - upper_anchor) / candle_range
    upper_shadow_limit = float(params["upper_shadow_max_ratio"])
    upper_shadow_controlled = (
        upper_shadow_ratio.lt(upper_shadow_limit)
        & ~np.isclose(upper_shadow_ratio, upper_shadow_limit, atol=1e-12, rtol=0.0)
    ).astype("boolean")

    b1_lookback = int(params["b1_lookback"])
    recent_b1 = (
        b1["entry_hit"]
        .fillna(False)
        .astype("int8")
        .shift(1)
        .rolling(b1_lookback, min_periods=1)
        .max()
    )
    b1_in_previous_3 = recent_b1.fillna(0).gt(0).astype("boolean")

    conditions = (
        white_above_yellow,
        j_below_55,
        rise_at_least_4,
        volume_expansion,
        upper_shadow_controlled,
        b1_in_previous_3,
    )
    passed_count = pd.Series(0, index=bars.index, dtype="int64")
    for condition in conditions:
        passed_count = passed_count + condition.fillna(False).astype("int64")
    entry_hit = pd.Series(True, index=bars.index, dtype="boolean")
    for condition in conditions:
        entry_hit = entry_hit & condition.fillna(False)
    score = passed_count.astype(float) / len(conditions) * 100.0

    return pd.DataFrame(
        {
            "white_above_yellow": white_above_yellow,
            "j_value": j_value,
            "j_below_55": j_below_55,
            "daily_return_pct": daily_return_pct.astype(float),
            "rise_at_least_4": rise_at_least_4,
            "volume_ratio_vs_prior_5": volume_ratio.astype(float),
            "volume_expansion_1_5x": volume_expansion,
            "upper_shadow_ratio": upper_shadow_ratio.astype(float),
            "upper_shadow_controlled": upper_shadow_controlled,
            "b1_in_previous_3": b1_in_previous_3,
            "passed_count": passed_count,
            "entry_hit": entry_hit.astype("boolean"),
            "score_0_100": score.astype(float),
        },
        index=bars.index,
    )


B2_V1 = FactorDefinition(
    name="zg.b2",
    version="1.0.0",
    description="严格 B2：五项当日确认且此前三个交易日出现严格 B1 v2",
    params=(
        FactorParam("j_threshold", 55.0, "number", "J 值上限"),
        FactorParam("rise_threshold_pct", 4.0, "number", "当日最小涨幅"),
        FactorParam("volume_ma_period", 5, "int", "前置均量周期"),
        FactorParam("volume_ratio_threshold", 1.5, "number", "放量倍数"),
        FactorParam("upper_shadow_max_ratio", 0.5, "number", "上影线最大振幅占比"),
        FactorParam("b1_lookback", 3, "int", "此前 B1 回看交易日"),
    ),
    required_columns=tuple(
        dict.fromkeys((*B1_V2.required_columns, "high", "low"))
    ),
    min_lookback=B1_V2.min_lookback + 3,
    output_columns=(
        FactorOutputColumn("white_above_yellow", "bool", "warmup"),
        FactorOutputColumn("j_value", "float", "warmup"),
        FactorOutputColumn("j_below_55", "bool", "warmup"),
        FactorOutputColumn("daily_return_pct", "float", "warmup"),
        FactorOutputColumn("rise_at_least_4", "bool", "warmup"),
        FactorOutputColumn("volume_ratio_vs_prior_5", "float", "warmup"),
        FactorOutputColumn("volume_expansion_1_5x", "bool", "warmup"),
        FactorOutputColumn("upper_shadow_ratio", "float", "missing_input"),
        FactorOutputColumn("upper_shadow_controlled", "bool", "warmup"),
        FactorOutputColumn("b1_in_previous_3", "bool", "warmup"),
        FactorOutputColumn("passed_count", "int", "never"),
        FactorOutputColumn("entry_hit", "bool", "warmup"),
        FactorOutputColumn("score_0_100", "float", "never"),
    ),
    compute=_compute_b2,
)

register(B2_V1)
