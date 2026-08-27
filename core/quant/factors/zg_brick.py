"""砖型图 v1 因子：Z 哥原版公式精确移植 + 基础/强入场信号 + 连续分数。

公式与 ``core/zg_indicators.py::calc_brick`` 逐位一致（黄金样本测试对齐）：
4 日 HHV/LLV、通达信 SMA(X,4,1)/SMA(X,6,1)、阈值 4。
基础买入信号 = 绿转红且收盘价在黄线上；柱体强度 > ``strong_ratio``（2/3）
为强红。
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
    _compute_dual_line,
    _daily_return_pct,
    _hhv,
    _llv,
    _sma_tdx,
)
from core.quant.factors.registry import register
from core.quant.factors import scoring


def _compute_brick_core(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    hhv_llv_n: int,
    sma1_n: int,
    sma2_n: int,
    threshold: float,
) -> pd.DataFrame:
    """与旧 calc_brick 相同的柱体序列计算。"""
    h, l, c = high.astype(float), low.astype(float), close.astype(float)
    hh = _hhv(h, hhv_llv_n)
    ll = _llv(l, hhv_llv_n)
    den = (hh - ll).replace(0, np.nan)

    var1a = ((hh - c) / den * 100 - 90).fillna(0)
    var2a = _sma_tdx(var1a, sma1_n, 1) + 100
    var3a = ((c - ll) / den * 100).fillna(0)
    var4a = _sma_tdx(var3a, sma2_n, 1)
    var5a = _sma_tdx(var4a, sma2_n, 1) + 100
    var6a = var5a - var2a

    bv = pd.Series(
        np.where(var6a > threshold, var6a - threshold, 0),
        index=close.index,
        dtype=float,
    )
    bp = bv.shift(1).fillna(0)

    is_red = bp < bv
    is_red_prev = is_red.shift(1).fillna(False)
    g2r = (~is_red_prev) & is_red
    r2g = is_red_prev & (~is_red)

    rc = np.zeros(len(bv), dtype=int)
    gc = np.zeros(len(bv), dtype=int)
    st = np.zeros(len(bv), dtype=float)
    r, g = 0, 0
    bv_arr = bv.to_numpy()
    bp_arr = bp.to_numpy()
    ir_arr = is_red.to_numpy()
    for i in range(len(bv)):
        if ir_arr[i]:
            r += 1
            g = 0
        else:
            g += 1
            r = 0
        rc[i], gc[i] = r, g
        cur_bar = abs(bv_arr[i] - bp_arr[i])
        prev_bar = abs(bv_arr[i - 1] - bv_arr[i - 2]) if i > 1 else 0
        st[i] = cur_bar / prev_bar if prev_bar > 0 else 0

    return pd.DataFrame(
        {
            "brick_value": bv,
            "is_red": is_red,
            "green_to_red": g2r,
            "red_to_green": r2g,
            "red_count": rc,
            "green_count": gc,
            "strength": st,
        },
        index=close.index,
    )


def _compute_brick(bars: pd.DataFrame, params: Mapping[str, Any]) -> pd.DataFrame:
    hhv_llv_n = int(params["hhv_llv_n"])
    sma1_n = int(params["sma1_n"])
    sma2_n = int(params["sma2_n"])
    threshold = float(params["threshold"])
    strong_ratio = float(params["strong_ratio"])
    yellow_mas = [int(p) for p in params["yellow_mas"]]
    freshness_horizon = int(params["freshness_horizon"])
    red_target = int(params["red_target"])

    high = bars["continuous_high"]
    low = bars["continuous_low"]
    close = bars["continuous_close"].astype(float)

    core = _compute_brick_core(high, low, close, hhv_llv_n, sma1_n, sma2_n, threshold)
    lines = _compute_dual_line(bars, {"white_span": 10, "yellow_mas": yellow_mas})
    close_above_yellow = lines["close_above_yellow"]

    basic = _boolean(core["green_to_red"] & close_above_yellow.fillna(False))
    strong = _boolean(basic & (core["strength"] > strong_ratio))

    daily_return = _daily_return_pct(close)
    score = scoring.brick_score(
        green_to_red=core["green_to_red"],
        red_count=pd.Series(core["red_count"], index=bars.index),
        strength=core["strength"],
        close_above_yellow=close_above_yellow,
        daily_return_pct=daily_return,
        strong_ratio=strong_ratio,
        freshness_horizon=freshness_horizon,
        red_target=red_target,
    )

    return pd.DataFrame(
        {
            "brick_value": core["brick_value"],
            "is_red": _boolean(core["is_red"]),
            "green_to_red": _boolean(core["green_to_red"]),
            "red_to_green": _boolean(core["red_to_green"]),
            "red_count": pd.Series(core["red_count"], index=bars.index, dtype="int64"),
            "green_count": pd.Series(core["green_count"], index=bars.index, dtype="int64"),
            "strength": core["strength"],
            "close_above_yellow": close_above_yellow,
            "basic_entry_signal": basic,
            "strong_entry_signal": strong,
            "score_0_100": score.astype(float),
        },
        index=bars.index,
    )


BRICK_V1 = FactorDefinition(
    name="zg.brick",
    version="1.0.0",
    description="砖型图 v1：4 日 HHV/LLV + 通达信 SMA + 阈值 4，绿转红且价在黄线上为基础买入信号",
    params=(
        FactorParam("hhv_llv_n", 4, "int", "HHV/LLV 周期"),
        FactorParam("sma1_n", 4, "int", "VAR2A 的 SMA 参数"),
        FactorParam("sma2_n", 6, "int", "VAR4A/VAR5A 的 SMA 参数"),
        FactorParam("threshold", 4.0, "number", "柱体阈值"),
        FactorParam("strong_ratio", 0.67, "number", "强红柱体强度阈值（约 2/3，与旧配置一致）"),
        FactorParam("yellow_mas", [14, 28, 57, 114], "int_list", "黄线 MA 周期列表"),
        FactorParam("freshness_horizon", 5, "int", "绿转红新鲜度衰减天数"),
        FactorParam("red_target", 3, "int", "红柱连续性满分目标"),
    ),
    required_columns=("continuous_high", "continuous_low", "continuous_close"),
    min_lookback=113,
    output_columns=(
        FactorOutputColumn("brick_value", "float", "warmup"),
        FactorOutputColumn("is_red", "bool", "never"),
        FactorOutputColumn("green_to_red", "bool", "never"),
        FactorOutputColumn("red_to_green", "bool", "never"),
        FactorOutputColumn("red_count", "int", "never"),
        FactorOutputColumn("green_count", "int", "never"),
        FactorOutputColumn("strength", "float", "never"),
        FactorOutputColumn("close_above_yellow", "bool", "warmup"),
        FactorOutputColumn("basic_entry_signal", "bool", "never"),
        FactorOutputColumn("strong_entry_signal", "bool", "never"),
        FactorOutputColumn("score_0_100", "float", "warmup"),
    ),
    compute=_compute_brick,
)
register(BRICK_V1)
