"""分项分数与组合分数（设计书 §7.6 的初始评分假设）。

所有拐点都是参数而非投资结论：单调但封顶的量比评分、当日涨幅不过热分段、
J 值超卖程度线性评分等。全部函数为纯向量化函数，NaN 输入传播为 NaN 分数，
绝不把空值当 0 或 False。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

# ====================================================================
# 基础评分形状
# ====================================================================


def capped_linear_score(
    value: pd.Series,
    floor: float = 1.0,
    cap: float = 2.5,
) -> pd.Series:
    """单调封顶评分：<=floor 得 0，>=cap 得 100，区间内线性。"""
    value = pd.Series(value).astype(float)
    score = (value - floor) / (cap - floor) * 100.0
    score = score.clip(lower=0.0, upper=100.0)
    return score.where(value.notna(), np.nan)


def banded_return_score(
    ret_pct: pd.Series,
    full_until: float = 3.0,
    zero_at: float = 9.5,
) -> pd.Series:
    """当日涨幅不过热评分：0 至 full_until 区间满分，之后线性衰减到 zero_at 为 0。

    负涨幅与超过 zero_at（接近涨停）均为 0。
    """
    ret = pd.Series(ret_pct).astype(float)
    score = pd.Series(np.nan, index=ret.index)
    low_band = ret.between(0.0, full_until)
    decay_band = ret.between(full_until, zero_at, inclusive="left")
    score[low_band] = 100.0
    score[decay_band] = (
        100.0 * (zero_at - ret[decay_band]) / (zero_at - full_until)
    )
    score[(ret < 0.0) | (ret >= zero_at)] = 0.0
    return score.where(ret.notna(), np.nan)


def oversold_score(
    j_value: pd.Series,
    floor: float = 0.0,
    ceiling: float = 16.0,
) -> pd.Series:
    """J 值超卖程度：<=floor 得 100，>=ceiling 得 0，区间内线性下降。"""
    j = pd.Series(j_value).astype(float)
    score = (ceiling - j) / (ceiling - floor) * 100.0
    score = score.clip(lower=0.0, upper=100.0)
    return score.where(j.notna(), np.nan)


def freshness_score(
    days_since_event: pd.Series,
    horizon: int = 5,
) -> pd.Series:
    """事件新鲜度：当天（0）100 分，随天数线性衰减，超过 horizon 为 0；无事件为 NaN。"""
    days = pd.Series(days_since_event).astype("Float64")
    score = (1.0 - days / horizon) * 100.0
    score = score.clip(lower=0.0, upper=100.0)
    return score.where(days.notna(), np.nan)


def proximity_score(
    distance_pct: pd.Series,
    full_until: float = 3.0,
    zero_at: float = 10.0,
) -> pd.Series:
    """距均线扩张评分：0 至 full_until 满分，之后线性衰减到 zero_at 为 0；跌破均线为 0。"""
    dist = pd.Series(distance_pct).astype(float)
    score = pd.Series(np.nan, index=dist.index)
    score[dist.between(0.0, full_until)] = 100.0
    decay = dist.between(full_until, zero_at, inclusive="left")
    score[decay] = 100.0 * (zero_at - dist[decay]) / (zero_at - full_until)
    score[dist < 0.0] = 0.0
    score[dist >= zero_at] = 0.0
    return score.where(dist.notna(), np.nan)


def continuity_score(
    count: pd.Series,
    target: int = 3,
) -> pd.Series:
    """连续计数评分：达到 target 得 100，线性上升；0 为 0。"""
    cnt = pd.Series(count).astype(float)
    score = (cnt / target) * 100.0
    score = score.clip(lower=0.0, upper=100.0)
    return score.where(cnt.notna(), np.nan)


def boolean_score(flag: pd.Series) -> pd.Series:
    """布尔转 0/100；NA 传播为 NaN。"""
    flags = pd.Series(flag)
    score = flags.astype("Float64") * 100.0
    return score.where(flags.notna(), np.nan)


# ====================================================================
# 三大主项内部评分（权重见设计书 §7.6）
# ====================================================================

B1_SUB_WEIGHTS = {
    "volume_structure": 0.30,
    "j_oversold": 0.25,
    "dual_line_trend": 0.20,
    "close_above_yellow": 0.15,
    "close_vs_previous": 0.10,
}

BRICK_SUB_WEIGHTS = {
    "green_to_red_freshness": 0.30,
    "bar_strength": 0.30,
    "close_above_yellow": 0.20,
    "red_continuity": 0.10,
    "return_not_overheated": 0.10,
}

DOUBLE_UP_FIVE_SUB_WEIGHTS = {
    "cross_freshness": 0.30,
    "volume_ratio_ma5": 0.35,
    "ma5_expansion": 0.20,
    "return_not_overheated": 0.15,
}


def _weighted_sum(
    scores: dict[str, pd.Series], weights: dict[str, float]
) -> pd.Series:
    total = None
    for key, weight in weights.items():
        part = scores[key].astype(float) * weight
        total = part if total is None else total + part
    assert total is not None
    return total


def b1_score(
    *,
    max_volume_ratio_30d_in_5d: pd.Series,
    j_value: pd.Series,
    white_above_yellow: pd.Series,
    close_above_yellow: pd.Series,
    close_not_below_previous_close: pd.Series,
    j_ceiling: float = 16.0,
    volume_ratio_cap: float = 2.5,
) -> pd.Series:
    """B1 内部 0-100 分：量能结构 30 / J 超卖 25 / 双线趋势 20 / 价在黄线上 15 / 收盘不破前收 10。"""
    scores = {
        "volume_structure": capped_linear_score(
            max_volume_ratio_30d_in_5d, floor=1.0, cap=volume_ratio_cap
        ),
        "j_oversold": oversold_score(j_value, floor=0.0, ceiling=j_ceiling),
        "dual_line_trend": boolean_score(white_above_yellow),
        "close_above_yellow": boolean_score(close_above_yellow),
        "close_vs_previous": boolean_score(close_not_below_previous_close),
    }
    return _weighted_sum(scores, B1_SUB_WEIGHTS)


def brick_score(
    *,
    green_to_red: pd.Series,
    red_count: pd.Series,
    strength: pd.Series,
    close_above_yellow: pd.Series,
    daily_return_pct: pd.Series,
    strong_ratio: float = 2.0 / 3.0,
    freshness_horizon: int = 5,
    red_target: int = 3,
) -> pd.Series:
    """砖型图内部 0-100 分：新鲜度 30 / 强度 30 / 价在黄线上 20 / 红柱连续 10 / 涨幅不过热 10。"""
    g2r_days = pd.Series(
        np.where(green_to_red.fillna(False).astype(bool), 0, np.nan),
        index=green_to_red.index,
        dtype="Float64",
    )
    # 非绿转红日按红柱计数近似新鲜度：红柱越多离转换点越远；
    # 绿柱日（red_count=0）没有红砖新鲜度可言，按 horizon 计（得 0 分）。
    red_days = pd.Series(red_count).astype("Float64") - 1.0
    g2r_days = g2r_days.fillna(red_days.where(red_days >= 0))
    g2r_days = g2r_days.fillna(float(freshness_horizon))
    scores = {
        "green_to_red_freshness": freshness_score(g2r_days, horizon=freshness_horizon),
        "bar_strength": capped_linear_score(strength, floor=0.0, cap=strong_ratio),
        "close_above_yellow": boolean_score(close_above_yellow),
        "red_continuity": continuity_score(red_count, target=red_target),
        "return_not_overheated": banded_return_score(daily_return_pct),
    }
    return _weighted_sum(scores, BRICK_SUB_WEIGHTS)


def double_up_five_score(
    *,
    days_since_cross: pd.Series,
    volume_ratio_ma5: pd.Series,
    distance_to_ma5_pct: pd.Series,
    daily_return_pct: pd.Series,
    volume_ratio_cap: float = 2.5,
) -> pd.Series:
    """双上五内部 0-100 分：上穿新鲜度 30 / 量比 35 / 距 MA5 扩张 20 / 涨幅不过热 15。"""
    scores = {
        "cross_freshness": freshness_score(days_since_cross, horizon=5),
        "volume_ratio_ma5": capped_linear_score(
            volume_ratio_ma5, floor=1.0, cap=volume_ratio_cap
        ),
        "ma5_expansion": proximity_score(distance_to_ma5_pct),
        "return_not_overheated": banded_return_score(daily_return_pct),
    }
    return _weighted_sum(scores, DOUBLE_UP_FIVE_SUB_WEIGHTS)


def double_up_five_v2_score(
    *,
    volume_ratio: pd.Series,
    close_location: pd.Series,
    upper_shadow_ratio: pd.Series,
    distance_to_ma5_pct: pd.Series,
    daily_return_pct: pd.Series,
    break_previous_high: pd.Series,
) -> pd.Series:
    """双上五 v2 连续质量分：量能、收盘质量、突破与不过热程度。"""
    volume = capped_linear_score(volume_ratio, floor=1.0, cap=2.5)
    close_quality = pd.Series(close_location, dtype=float).clip(0.0, 1.0) * 100.0
    shadow_quality = (
        1.0 - pd.Series(upper_shadow_ratio, dtype=float)
    ).clip(0.0, 1.0) * 100.0
    candle_quality = close_quality * 0.6 + shadow_quality * 0.4
    return (
        volume * 0.25
        + candle_quality * 0.20
        + boolean_score(break_previous_high) * 0.15
        + proximity_score(
            distance_to_ma5_pct,
            full_until=1.0,
            zero_at=3.0,
        )
        * 0.10
        + banded_return_score(
            daily_return_pct,
            full_until=3.0,
            zero_at=5.0,
        )
        * 0.05
        + 25.0
    ).clip(0.0, 100.0)


def b1_v3_score(
    *,
    impulse_gain_pct: pd.Series,
    peak_recency_days: pd.Series,
    up_down_volume_ratio: pd.Series,
    pullback_volume_ratio: pd.Series,
    retracement_ratio: pd.Series,
    j_value: pd.Series,
) -> pd.Series:
    """结构化 B1 v3 连续分：主升、阳量优势、缩量回踩与超卖。"""
    impulse = capped_linear_score(impulse_gain_pct, floor=12.0, cap=30.0)
    recency = freshness_score(
        pd.Series(peak_recency_days, dtype="Float64") - 2.0,
        horizon=8,
    )
    impulse_component = impulse * 0.7 + recency * 0.3
    volume_component = capped_linear_score(
        up_down_volume_ratio,
        floor=1.2,
        cap=3.0,
    )
    pullback_component = (
        (0.70 - pd.Series(pullback_volume_ratio, dtype=float)) / 0.40 * 100.0
    ).clip(0.0, 100.0)
    retracement_component = (
        1.0
        - (pd.Series(retracement_ratio, dtype=float) - 0.325).abs() / 0.175
    ).clip(0.0, 1.0) * 100.0
    oversold_component = oversold_score(j_value, floor=0.0, ceiling=16.0)
    return (
        impulse_component * 0.20
        + volume_component * 0.25
        + pullback_component * 0.25
        + retracement_component * 0.15
        + oversold_component * 0.15
    ).clip(0.0, 100.0)


def composite_score(
    b1: pd.Series,
    brick: pd.Series,
    double_up_five: pd.Series,
) -> pd.Series:
    """组合总分：三大主项各占 1/3；任一主项缺失（NaN）则总分为 NaN，不静默降权。"""
    return (
        b1.astype(float) / 3.0
        + pd.Series(brick).astype(float) / 3.0
        + pd.Series(double_up_five).astype(float) / 3.0
    )
