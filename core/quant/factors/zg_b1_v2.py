"""B1 v2：严格 B1 + 缩量小阳线 + 最近 10 日无 S1。"""
from __future__ import annotations

from typing import Any, Mapping

import pandas as pd

from core.quant.factors.base import (
    FactorDefinition,
    FactorOutputColumn,
    FactorParam,
)
from core.quant.factors.registry import register
from core.quant.factors.zg_b1 import B1_V1, _compute_b1


_V1_PARAM_NAMES = {param.name for param in B1_V1.params}


def _compute_b1_v2(
    bars: pd.DataFrame,
    params: Mapping[str, Any],
) -> pd.DataFrame:
    base = _compute_b1(
        bars,
        {name: params[name] for name in _V1_PARAM_NAMES},
    )
    open_price = bars["open"].astype(float)
    close = bars["close"].astype(float)
    pre_close = bars["pre_close"].astype(float)
    volume = bars["volume_shares"].astype(float)

    body_pct = (close / open_price - 1.0) * 100.0
    small_positive_candle = (
        (close > open_price)
        & (body_pct <= float(params["small_body_max_pct"]) + 1e-9)
    ).astype("boolean")
    volume_contracts = (volume < volume.shift(1)).astype("boolean")

    decline_pct = (pre_close - close) / pre_close * 100.0
    prior_volume_average = volume.shift(1).rolling(
        int(params["s1_volume_ma_period"]),
        min_periods=int(params["s1_volume_ma_period"]),
    ).mean()
    s1_signal = (
        (decline_pct >= float(params["s1_decline_pct"]))
        & (close < open_price)
        & (prior_volume_average > 0)
        & (
            volume
            > prior_volume_average * float(params["s1_volume_ratio"])
        )
    ).astype("boolean")
    recent_s1 = s1_signal.shift(1).rolling(
        int(params["s1_exclusion_lookback"]),
        min_periods=1,
    ).max()
    no_s1_previous_10 = recent_s1.fillna(False).eq(False).astype("boolean")
    entry_hit = (
        base["strict_hit_4_of_4"].fillna(False)
        & small_positive_candle.fillna(False)
        & volume_contracts.fillna(False)
        & no_s1_previous_10.fillna(False)
    ).astype("boolean")

    return base.assign(
        small_positive_candle=small_positive_candle,
        volume_contracts=volume_contracts,
        s1_signal=s1_signal,
        no_s1_previous_10=no_s1_previous_10,
        entry_hit=entry_hit,
    )


B1_V2 = FactorDefinition(
    name="zg.b1",
    version="2.0.0",
    description="B1 v2：严格四项、缩量小阳线且此前 10 日无 S1",
    params=(
        *B1_V1.params,
        FactorParam("small_body_max_pct", 3.0, "number", "小阳线最大实体涨幅"),
        FactorParam("s1_decline_pct", 3.0, "number", "S1 最小跌幅"),
        FactorParam("s1_volume_ratio", 1.5, "number", "S1 放量倍数"),
        FactorParam("s1_volume_ma_period", 5, "int", "S1 前置均量周期"),
        FactorParam("s1_exclusion_lookback", 10, "int", "S1 排除窗口"),
    ),
    required_columns=tuple(
        dict.fromkeys((*B1_V1.required_columns, "open", "close", "pre_close"))
    ),
    min_lookback=B1_V1.min_lookback,
    output_columns=(
        *B1_V1.output_columns,
        FactorOutputColumn("small_positive_candle", "bool", "warmup"),
        FactorOutputColumn("volume_contracts", "bool", "warmup"),
        FactorOutputColumn("s1_signal", "bool", "warmup"),
        FactorOutputColumn("no_s1_previous_10", "bool", "warmup"),
        FactorOutputColumn("entry_hit", "bool", "warmup"),
    ),
    compute=_compute_b1_v2,
)

register(B1_V2)
