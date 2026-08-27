"""双上五 v1 因子：近 5 日上穿 MA5 + 站稳 MA5 + 量超 5 日均量。

信号日必须同时满足（设计书 §2.3）：
1. 最近 ``cross_lookback`` 个交易日内至少一次收盘价由 <= MA5 上穿到 MA5 上方。
2. 当前收盘价仍高于 MA5。
3. 当前成交量大于含当日在内的 ``volume_ma_period`` 日平均成交量。

市值、MA20/MA60、换手率、近期涨停都不属于硬条件；它们是独立可选因子。
"""
from __future__ import annotations

from typing import Any, Mapping

import numpy as np
import pandas as pd

from core.quant.factors.base import (
    FactorDefinition,
    FactorOutputColumn,
    FactorParam,
)
from core.quant.factors.common import _boolean, _daily_return_pct
from core.quant.factors.registry import register
from core.quant.factors import scoring


def _compute_double_up_five(bars: pd.DataFrame, params: Mapping[str, Any]) -> pd.DataFrame:
    ma_period = int(params["ma_period"])
    cross_lookback = int(params["cross_lookback"])
    volume_ma_period = int(params["volume_ma_period"])
    volume_ratio_cap = float(params["volume_ratio_cap"])

    close = bars["continuous_close"].astype(float)
    volume = bars["volume_shares"].astype(float)

    ma = close.rolling(ma_period, min_periods=ma_period).mean()
    prev_close = close.shift(1)
    prev_ma = ma.shift(1)

    known = ma.notna() & prev_ma.notna() & close.notna() & prev_close.notna()
    crossed_today = (close > ma) & (prev_close <= prev_ma)
    crossed_today = crossed_today.where(known)

    crossed_int = crossed_today.fillna(False).astype(int)
    crossed_within = (
        crossed_int.rolling(cross_lookback, min_periods=1).max().astype(bool)
    )
    # 窗口内尚无可判定日（如上市头几天）时无法断言，置 NA 而不是 False。
    window_known = (
        known.rolling(cross_lookback, min_periods=1).max().astype(bool)
    )
    crossed_within = pd.Series(
        np.where(window_known, crossed_within, np.nan), index=bars.index
    ).astype("boolean")

    # days_since_cross：距最近一次上穿的交易日数；窗口内无上穿为 NA。
    up_arr = crossed_int.to_numpy()
    days = np.full(len(close), np.nan)
    last_cross = -1
    for i in range(len(up_arr)):
        if up_arr[i]:
            last_cross = i
        if last_cross >= 0 and i - last_cross < cross_lookback:
            days[i] = i - last_cross
    days_since = pd.Series(days, index=bars.index, dtype="Int64")

    close_above = _boolean(close > ma, known=ma.notna())
    distance = (close - ma) / ma * 100.0

    volume_ma = volume.rolling(volume_ma_period, min_periods=volume_ma_period).mean()
    volume_ratio = volume / volume_ma.replace(0.0, np.nan)
    volume_above = _boolean(
        volume > volume_ma, known=volume_ma.notna() & volume.notna()
    )

    hit = _boolean(crossed_within & close_above & volume_above)

    daily_return = _daily_return_pct(close)
    score = scoring.double_up_five_score(
        days_since_cross=days_since,
        volume_ratio_ma5=volume_ratio,
        distance_to_ma5_pct=distance,
        daily_return_pct=daily_return,
        volume_ratio_cap=volume_ratio_cap,
    )

    return pd.DataFrame(
        {
            "crossed_ma5_today": crossed_today.astype("boolean"),
            "crossed_ma5_within_5d": crossed_within,
            "days_since_cross": days_since,
            "close_above_ma5": close_above,
            "distance_to_ma5_pct": distance,
            "volume_ma5": volume_ma,
            "volume_ratio_ma5": volume_ratio,
            "volume_above_ma5": volume_above,
            "daily_return_pct": daily_return,
            "hit": hit,
            "score_0_100": score.astype(float),
        },
        index=bars.index,
    )


DOUBLE_UP_FIVE_V1 = FactorDefinition(
    name="price_volume.double_up_five",
    version="1.0.0",
    description="双上五 v1：近 5 日收盘上穿 MA5、当前站稳 MA5、量超 5 日均量三者同时成立",
    params=(
        FactorParam("ma_period", 5, "int", "价格均线周期"),
        FactorParam("cross_lookback", 5, "int", "上穿回看天数"),
        FactorParam("volume_ma_period", 5, "int", "量均线周期"),
        FactorParam("volume_ratio_cap", 2.5, "number", "量比评分封顶值"),
    ),
    required_columns=("continuous_close", "volume_shares"),
    min_lookback=5,
    output_columns=(
        FactorOutputColumn("crossed_ma5_today", "bool", "warmup"),
        FactorOutputColumn("crossed_ma5_within_5d", "bool", "warmup"),
        FactorOutputColumn("days_since_cross", "int", "missing_input"),
        FactorOutputColumn("close_above_ma5", "bool", "warmup"),
        FactorOutputColumn("distance_to_ma5_pct", "float", "warmup"),
        FactorOutputColumn("volume_ma5", "float", "warmup"),
        FactorOutputColumn("volume_ratio_ma5", "float", "warmup"),
        FactorOutputColumn("volume_above_ma5", "bool", "warmup"),
        FactorOutputColumn("daily_return_pct", "float", "warmup"),
        FactorOutputColumn("hit", "bool", "warmup"),
        FactorOutputColumn("score_0_100", "float", "missing_input"),
    ),
    compute=_compute_double_up_five,
)
register(DOUBLE_UP_FIVE_V1)
