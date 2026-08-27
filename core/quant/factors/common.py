"""公共因子：MA、收益率、量比、涨停、均线穿越、双线、KDJ、换手率。

- 指标计算使用连续复权价（``continuous_*``）与股数口径成交量。
- 通达信函数（``_sma_tdx``/``_hhv``/``_llv``）是从 ``core/zg_indicators.py``
  精确移植的纯函数，黄金样本测试保证两者逐列一致。
- 换手率依赖标准 K 线契约之外的可选列 ``turnover_rate``；缺失时输出空值
  并标记 ``turnover_source``，不把空值当 False。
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
from core.quant.factors.registry import register

# ====================================================================
# 通达信基础函数（与 core.zg_indicators 逐位一致）
# ====================================================================


def _sma_tdx(s: pd.Series, n: int, m: int) -> pd.Series:
    """通达信 SMA(X,N,M) = (M*X + (N-M)*Y') / N"""
    out = np.empty(len(s), dtype=float)
    first = s.first_valid_index()
    if first is None:
        return pd.Series(np.nan, index=s.index)
    p = s.index.get_loc(first)
    out[:p] = np.nan
    out[p] = float(s.iloc[p])
    vals = s.to_numpy(dtype=float, na_value=0.0)
    for i in range(p + 1, len(s)):
        out[i] = (m * vals[i] + (n - m) * out[i - 1]) / n
    return pd.Series(out, index=s.index)


def _hhv(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=1).max()


def _llv(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=1).min()


def _boolean(series: pd.Series, known: pd.Series | None = None) -> pd.Series:
    """比较结果转可空布尔：输入未知处为 NA，不与 False 混淆。"""
    if known is None:
        return series.astype("boolean")
    return series.where(known).astype("boolean")


def _daily_return_pct(close: pd.Series) -> pd.Series:
    return close.pct_change(fill_method=None) * 100.0


# ====================================================================
# price.ma — 均线
# ====================================================================


def _compute_ma(bars: pd.DataFrame, params: Mapping[str, Any]) -> pd.DataFrame:
    period = int(params["period"])
    close = bars["continuous_close"].astype(float)
    ma = close.rolling(period, min_periods=period).mean()
    return pd.DataFrame({"ma": ma.astype(float)}, index=bars.index)


_MA = FactorDefinition(
    name="price.ma",
    version="1.0.0",
    description="收盘价连续复权序列的 N 日简单均线",
    params=(FactorParam("period", 5, "int", "均线周期"),),
    required_columns=("continuous_close",),
    min_lookback=4,
    output_columns=(FactorOutputColumn("ma", "float", "warmup"),),
    compute=_compute_ma,
)
register(_MA)


# ====================================================================
# price.return — 当日与 N 日收益率
# ====================================================================


def _compute_return(bars: pd.DataFrame, params: Mapping[str, Any]) -> pd.DataFrame:
    n = int(params["n"])
    close = bars["continuous_close"].astype(float)
    return_n = (close / close.shift(n) - 1.0) * 100.0
    return pd.DataFrame(
        {
            "daily_return_pct": _daily_return_pct(close),
            "return_n_pct": return_n,
        },
        index=bars.index,
    )


_RETURN = FactorDefinition(
    name="price.return",
    version="1.0.0",
    description="连续复权收盘价的当日涨幅与 N 日涨幅（百分比）",
    params=(FactorParam("n", 5, "int", "N 日涨幅窗口"),),
    required_columns=("continuous_close",),
    min_lookback=5,
    output_columns=(
        FactorOutputColumn("daily_return_pct", "float", "warmup"),
        FactorOutputColumn("return_n_pct", "float", "warmup"),
    ),
    compute=_compute_return,
)
register(_RETURN)


# ====================================================================
# volume.ma / volume.ratio — 量均线与量比
# ====================================================================


def _compute_volume_ma(bars: pd.DataFrame, params: Mapping[str, Any]) -> pd.DataFrame:
    period = int(params["period"])
    volume = bars["volume_shares"].astype(float)
    volume_ma = volume.rolling(period, min_periods=period).mean()
    return pd.DataFrame({"volume_ma": volume_ma}, index=bars.index)


_VOLUME_MA = FactorDefinition(
    name="volume.ma",
    version="1.0.0",
    description="成交量（股）N 日均线",
    params=(FactorParam("period", 5, "int", "均线周期"),),
    required_columns=("volume_shares",),
    min_lookback=4,
    output_columns=(FactorOutputColumn("volume_ma", "float", "warmup"),),
    compute=_compute_volume_ma,
)
register(_VOLUME_MA)


def _compute_volume_ratio(bars: pd.DataFrame, params: Mapping[str, Any]) -> pd.DataFrame:
    period = int(params["period"])
    volume = bars["volume_shares"].astype(float)
    ma = volume.rolling(period, min_periods=period).mean().replace(0.0, np.nan)
    return pd.DataFrame({"volume_ratio": (volume / ma)}, index=bars.index)


_VOLUME_RATIO = FactorDefinition(
    name="volume.ratio",
    version="1.0.0",
    description="当日成交量与 N 日均量之比",
    params=(FactorParam("period", 5, "int", "均量周期"),),
    required_columns=("volume_shares",),
    min_lookback=4,
    output_columns=(FactorOutputColumn("volume_ratio", "float", "warmup"),),
    compute=_compute_volume_ratio,
)
register(_VOLUME_RATIO)


# ====================================================================
# price.limit_up — 涨停识别
# ====================================================================


def _compute_limit_up(bars: pd.DataFrame, params: Mapping[str, Any]) -> pd.DataFrame:
    n = int(params["n"])
    close = bars["close"].astype(float)
    up_limit = bars["up_limit"].astype(float)
    is_limit_up = _boolean(
        close >= up_limit * (1.0 - 1e-9), known=up_limit.notna() & close.notna()
    )
    within_n = (
        is_limit_up.fillna(False)
        .astype(int)
        .rolling(n, min_periods=1)
        .max()
        .astype(bool)
    )
    return pd.DataFrame(
        {
            "is_limit_up_today": is_limit_up,
            "limit_up_within_n_days": within_n,
        },
        index=bars.index,
    )


_LIMIT_UP = FactorDefinition(
    name="price.limit_up",
    version="1.0.0",
    description="以真实未复权收盘价对比当日涨停价识别涨停，并给出近 N 日是否涨停",
    params=(FactorParam("n", 10, "int", "回看天数"),),
    required_columns=("close", "up_limit"),
    min_lookback=0,
    output_columns=(
        FactorOutputColumn("is_limit_up_today", "bool", "missing_input"),
        FactorOutputColumn("limit_up_within_n_days", "bool", "never"),
    ),
    compute=_compute_limit_up,
)
register(_LIMIT_UP)


# ====================================================================
# price.ma_cross — 均线穿越与距离
# ====================================================================


def _compute_ma_cross(bars: pd.DataFrame, params: Mapping[str, Any]) -> pd.DataFrame:
    period = int(params["period"])
    close = bars["continuous_close"].astype(float)
    ma = close.rolling(period, min_periods=period).mean()
    prev_close = close.shift(1)
    prev_ma = ma.shift(1)

    known = ma.notna() & prev_ma.notna() & close.notna() & prev_close.notna()
    crossed_up = (close > ma) & (prev_close <= prev_ma)
    crossed_down = (close < ma) & (prev_close >= prev_ma)
    crossed_up = crossed_up.where(known)
    crossed_down = crossed_down.where(known)

    # days_since_cross_up：距离最近一次上穿的交易日数；窗口外或未发生为 NA。
    up_int = crossed_up.fillna(False).astype(int).to_numpy()
    days = np.full(len(close), np.nan)
    last_cross = -1
    for i in range(len(up_int)):
        if up_int[i]:
            last_cross = i
        if last_cross >= 0:
            days[i] = i - last_cross
    days_since = pd.Series(days, index=bars.index, dtype="Int64")

    above = _boolean(close > ma, known=ma.notna())
    distance = (close - ma) / ma * 100.0

    return pd.DataFrame(
        {
            "crossed_up_today": crossed_up.astype("boolean"),
            "crossed_down_today": crossed_down.astype("boolean"),
            "days_since_cross_up": days_since,
            "close_above_ma": above,
            "distance_to_ma_pct": distance,
        },
        index=bars.index,
    )


_MA_CROSS = FactorDefinition(
    name="price.ma_cross",
    version="1.0.0",
    description="收盘价对 N 日均线的上穿/下穿、距上次上穿天数、是否在均线上方及距离百分比",
    params=(FactorParam("period", 5, "int", "均线周期"),),
    required_columns=("continuous_close",),
    min_lookback=5,
    output_columns=(
        FactorOutputColumn("crossed_up_today", "bool", "warmup"),
        FactorOutputColumn("crossed_down_today", "bool", "warmup"),
        FactorOutputColumn("days_since_cross_up", "int", "missing_input"),
        FactorOutputColumn("close_above_ma", "bool", "warmup"),
        FactorOutputColumn("distance_to_ma_pct", "float", "warmup"),
    ),
    compute=_compute_ma_cross,
)
register(_MA_CROSS)


# ====================================================================
# zg.dual_line — 白线/黄线（与旧实现兼容）
# ====================================================================


def _white_line(close: pd.Series, span: int) -> pd.Series:
    e1 = close.ewm(span=span, adjust=False).mean()
    return e1.ewm(span=span, adjust=False).mean()


def _yellow_line(close: pd.Series, periods: list[int]) -> pd.Series:
    mas = [close.rolling(p, min_periods=1).mean() for p in periods]
    return sum(mas) / len(mas)


def _compute_dual_line(bars: pd.DataFrame, params: Mapping[str, Any]) -> pd.DataFrame:
    span = int(params["white_span"])
    yellow_periods = [int(p) for p in params["yellow_mas"]]
    close = bars["continuous_close"].astype(float)
    white = _white_line(close, span)
    yellow = _yellow_line(close, yellow_periods)
    return pd.DataFrame(
        {
            "white_line": white,
            "yellow_line": yellow,
            "white_above_yellow": _boolean(white > yellow),
            "close_above_yellow": _boolean(close > yellow),
            "distance_to_yellow_pct": (close - yellow) / yellow * 100.0,
        },
        index=bars.index,
    )


_DUAL_LINE = FactorDefinition(
    name="zg.dual_line",
    version="1.0.0",
    description="Z 哥双线系统：白线=双重 EMA(span)，黄线=多条 MA 均值（与 zg_indicators 兼容）",
    params=(
        FactorParam("white_span", 10, "int", "白线 EMA 周期"),
        FactorParam("yellow_mas", [14, 28, 57, 114], "int_list", "黄线 MA 周期列表"),
    ),
    required_columns=("continuous_close",),
    min_lookback=113,
    output_columns=(
        FactorOutputColumn("white_line", "float", "warmup"),
        FactorOutputColumn("yellow_line", "float", "warmup"),
        FactorOutputColumn("white_above_yellow", "bool", "warmup"),
        FactorOutputColumn("close_above_yellow", "bool", "warmup"),
        FactorOutputColumn("distance_to_yellow_pct", "float", "warmup"),
    ),
    compute=_compute_dual_line,
)
register(_DUAL_LINE)


# ====================================================================
# zg.kdj — KDJ（与旧实现兼容）
# ====================================================================


def _compute_kdj(bars: pd.DataFrame, params: Mapping[str, Any]) -> pd.DataFrame:
    n = int(params["n"])
    m1 = int(params["m1"])
    m2 = int(params["m2"])
    high = bars["continuous_high"].astype(float)
    low = bars["continuous_low"].astype(float)
    close = bars["continuous_close"].astype(float)

    lo = low.rolling(n, min_periods=1).min()
    hi = high.rolling(n, min_periods=1).max()
    rsv = ((close - lo) / (hi - lo).replace(0, np.nan) * 100).fillna(50)

    k = np.empty(len(close), dtype=float)
    d = np.empty(len(close), dtype=float)
    k[0] = d[0] = 50.0
    rv = rsv.to_numpy(dtype=float)
    for i in range(1, len(close)):
        k[i] = (m1 - 1) / m1 * k[i - 1] + rv[i] / m1
        d[i] = (m2 - 1) / m2 * d[i - 1] + k[i] / m2
    j = 3 * k - 2 * d
    return pd.DataFrame(
        {"k_value": k, "d_value": d, "j_value": j},
        index=bars.index,
    )


_KDJ = FactorDefinition(
    name="zg.kdj",
    version="1.0.0",
    description="Z 哥 KDJ（通达信口径，RSV 平滑参数 N/M1/M2，与 zg_indicators 兼容）",
    params=(
        FactorParam("n", 9, "int", "RSV 周期"),
        FactorParam("m1", 3, "int", "K 平滑"),
        FactorParam("m2", 3, "int", "D 平滑"),
    ),
    required_columns=("continuous_high", "continuous_low", "continuous_close"),
    min_lookback=8,
    output_columns=(
        FactorOutputColumn("k_value", "float", "warmup"),
        FactorOutputColumn("d_value", "float", "warmup"),
        FactorOutputColumn("j_value", "float", "warmup"),
    ),
    compute=_compute_kdj,
)
register(_KDJ)


# ====================================================================
# volume.turnover — 换手率（可选扩展列）
# ====================================================================

TURNOVER_COLUMN = "turnover_rate"


def _compute_turnover(bars: pd.DataFrame, params: Mapping[str, Any]) -> pd.DataFrame:
    period = int(params["period"])
    if TURNOVER_COLUMN not in bars.columns:
        return pd.DataFrame(
            {
                "turnover_rate": pd.Series(np.nan, index=bars.index),
                "turnover_ma": pd.Series(np.nan, index=bars.index),
            },
            index=bars.index,
        )
    turnover = pd.to_numeric(bars[TURNOVER_COLUMN], errors="coerce").astype(float)
    turnover_ma = turnover.rolling(period, min_periods=period).mean()
    return pd.DataFrame(
        {
            "turnover_rate": turnover,
            "turnover_ma": turnover_ma,
        },
        index=bars.index,
    )


_TURNOVER = FactorDefinition(
    name="volume.turnover",
    version="1.0.0",
    description="换手率及其 N 日均值；依赖标准 K 线之外的可选列 turnover_rate，缺失输出空值",
    params=(FactorParam("period", 5, "int", "换手率均线周期"),),
    required_columns=(),
    min_lookback=4,
    output_columns=(
        FactorOutputColumn("turnover_rate", "float", "missing_input"),
        FactorOutputColumn("turnover_ma", "float", "missing_input"),
    ),
    compute=_compute_turnover,
)
register(_TURNOVER)


__all__ = ["TURNOVER_COLUMN"]
