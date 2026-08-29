"""B1 v1 因子：严格 4/4、旧版 4/5 兼容命中与连续分数。

兼容口径与 ``core/zg_screen.py::screen_B1`` 一致（黄金样本测试对齐）：
- 白线高于黄线（双重 EMA10 vs MA14/28/57/114 均值）。
- J < 16（参数 ``j_threshold``）。
- 收盘价在黄线上。
- 近 ``spike_lookback`` 日内出现过当日量 / 30 日均量 >= ``spike_ratio``。
- 收盘不低于前收（旧代码误称“阳线收盘”，本平台统一用后一个名称）。

严格信号只采用前四项且必须全部成立；第五项仅为旧策略兼容保留。
``score_0_100`` 是连续分数，不与布尔信号混用。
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
from core.quant.factors.common import (
    _boolean,
    _compute_kdj,
    _compute_dual_line,
    _daily_return_pct,
)
from core.quant.factors.registry import register
from core.quant.factors import scoring


def _compute_b1(bars: pd.DataFrame, params: Mapping[str, Any]) -> pd.DataFrame:
    j_threshold = float(params["j_threshold"])
    spike_lookback = int(params["spike_lookback"])
    volume_ma_period = int(params["volume_ma_period"])
    spike_ratio = float(params["spike_ratio"])
    compat_pass_required = int(params["compat_pass_required"])
    volume_ratio_cap = float(params["volume_ratio_cap"])

    close = bars["continuous_close"].astype(float)
    volume = bars["volume_shares"].astype(float)

    lines = _compute_dual_line(bars, {"white_span": 10, "yellow_mas": [14, 28, 57, 114]})
    kdj = _compute_kdj(bars, {"n": 9, "m1": 3, "m2": 3})

    white_above_yellow = lines["white_above_yellow"]
    close_above_yellow = lines["close_above_yellow"]
    j_value = kdj["j_value"]
    j_below = _boolean(j_value < j_threshold)

    # 与旧实现一致：30 日均量用 min_periods=1，0 值视为缺失。
    avg30 = volume.rolling(volume_ma_period, min_periods=1).mean().replace(0.0, np.nan)
    volume_ratio = volume / avg30
    max_ratio_in_window = volume_ratio.rolling(
        spike_lookback, min_periods=1
    ).max()
    volume_spike = _boolean(
        max_ratio_in_window >= spike_ratio, known=max_ratio_in_window.notna()
    )

    prev_close = close.shift(1)
    close_not_below = _boolean(
        close >= prev_close, known=prev_close.notna() & close.notna()
    )

    sub_items = [
        white_above_yellow,
        j_below,
        close_above_yellow,
        volume_spike,
        close_not_below,
    ]
    passed_count = pd.Series(
        np.zeros(len(bars), dtype=np.int64), index=bars.index
    )
    for item in sub_items:
        passed_count = passed_count + item.fillna(False).astype("int64")
    compat_hit = _boolean(passed_count >= compat_pass_required)
    strict_hit = _boolean(
        white_above_yellow.fillna(False)
        & j_below.fillna(False)
        & close_above_yellow.fillna(False)
        & volume_spike.fillna(False)
    )

    score = scoring.b1_score(
        max_volume_ratio_30d_in_5d=max_ratio_in_window,
        j_value=j_value,
        white_above_yellow=white_above_yellow,
        close_above_yellow=close_above_yellow,
        close_not_below_previous_close=close_not_below,
        j_ceiling=j_threshold,
        volume_ratio_cap=volume_ratio_cap,
    )

    return pd.DataFrame(
        {
            "white_above_yellow": white_above_yellow,
            "j_value": j_value,
            "j_below_16": j_below,
            "close_above_yellow": close_above_yellow,
            "max_volume_ratio_30d_in_5d": max_ratio_in_window.astype(float),
            "volume_spike_2_4x": volume_spike,
            "close_not_below_previous_close": close_not_below,
            "passed_count": passed_count,
            "compat_hit_4_of_5": compat_hit,
            "strict_hit_4_of_4": strict_hit,
            "score_0_100": score.astype(float),
        },
        index=bars.index,
    )


B1_V1 = FactorDefinition(
    name="zg.b1",
    version="1.0.0",
    description="B1 战法 v1：严格四项全满足，同时保留旧五项 4/5 兼容命中",
    params=(
        FactorParam("j_threshold", 16.0, "number", "J 值超卖阈值"),
        FactorParam("spike_lookback", 5, "int", "倍量回看天数"),
        FactorParam("volume_ma_period", 30, "int", "均量周期"),
        FactorParam("spike_ratio", 2.4, "number", "倍量阈值"),
        FactorParam("compat_pass_required", 4, "int", "兼容命中的最少通过子项数"),
        FactorParam("volume_ratio_cap", 2.5, "number", "量能结构评分封顶值"),
    ),
    required_columns=("continuous_close", "continuous_high", "continuous_low", "volume_shares"),
    min_lookback=113,
    output_columns=(
        FactorOutputColumn("white_above_yellow", "bool", "warmup"),
        FactorOutputColumn("j_value", "float", "warmup"),
        FactorOutputColumn("j_below_16", "bool", "warmup"),
        FactorOutputColumn("close_above_yellow", "bool", "warmup"),
        FactorOutputColumn("max_volume_ratio_30d_in_5d", "float", "warmup"),
        FactorOutputColumn("volume_spike_2_4x", "bool", "warmup"),
        FactorOutputColumn("close_not_below_previous_close", "bool", "warmup"),
        FactorOutputColumn("passed_count", "int", "never"),
        FactorOutputColumn("compat_hit_4_of_5", "bool", "warmup"),
        FactorOutputColumn("strict_hit_4_of_4", "bool", "warmup"),
        FactorOutputColumn("score_0_100", "float", "warmup"),
    ),
    compute=_compute_b1,
)
register(B1_V1)
