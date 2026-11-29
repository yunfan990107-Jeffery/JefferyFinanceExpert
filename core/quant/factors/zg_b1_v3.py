"""结构化 B1 v3：第一波主升后的缩量回踩。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

import numpy as np
import pandas as pd

from core.quant.factors import scoring
from core.quant.factors.base import FactorDefinition, FactorOutputColumn, FactorParam
from core.quant.factors.registry import register
from core.quant.factors.zg_b1_v2 import B1_V2, _compute_b1_v2


_V2_PARAM_NAMES = {param.name for param in B1_V2.params}


@dataclass(frozen=True)
class WaveStructure:
    start_position: int
    peak_position: int
    impulse_days: int
    impulse_gain_pct: float
    up_volume_sum: float
    down_volume_sum: float
    up_down_volume_ratio: float
    up_day_count: int
    down_day_count: int
    pullback_days: int
    retracement_ratio: float
    pullback_volume_ratio: float
    pullback_volume_contracting: bool
    pullback_has_s1: bool


def locate_wave(
    bars: pd.DataFrame,
    signal_position: int,
    params: Mapping[str, Any],
) -> WaveStructure | None:
    if signal_position < 0 or signal_position >= len(bars):
        return None
    work = bars.reset_index(drop=True)
    peak_left = max(0, signal_position - int(params["peak_lookback"]))
    peak_right = signal_position - int(params["min_pullback_days"])
    if peak_right < peak_left:
        return None

    peak_slice = work.loc[peak_left:peak_right, "continuous_high"].astype(float)
    if peak_slice.empty or peak_slice.isna().all():
        return None
    peak_value = float(peak_slice.max())
    peak_position = int(peak_slice.index[peak_slice.eq(peak_value)][-1])
    pullback_days = signal_position - peak_position
    if not (
        int(params["min_pullback_days"])
        <= pullback_days
        <= int(params["max_pullback_days"])
    ):
        return None

    trough_left = max(0, peak_position - int(params["trough_lookback"]))
    trough_right = peak_position - 1
    if trough_right < trough_left:
        return None
    trough_slice = work.loc[
        trough_left:trough_right,
        "continuous_low",
    ].astype(float)
    if trough_slice.empty or trough_slice.isna().all():
        return None
    trough_value = float(trough_slice.min())
    start_position = int(trough_slice.index[trough_slice.eq(trough_value)][0])
    impulse_days = peak_position - start_position + 1
    if impulse_days < int(params["min_impulse_days"]):
        return None

    peak_price = float(work.loc[peak_position, "continuous_high"])
    start_price = float(work.loc[start_position, "continuous_low"])
    signal_close = float(work.loc[signal_position, "continuous_close"])
    price_span = peak_price - start_price
    if not np.isfinite(price_span) or price_span <= 0.0 or start_price <= 0.0:
        return None

    impulse = work.loc[start_position:peak_position]
    close = impulse["continuous_close"].astype(float)
    previous_close = (
        work["continuous_close"].astype(float).shift(1).loc[start_position:peak_position]
    )
    volume = impulse["volume_shares"].astype(float)
    up_mask = close > previous_close
    down_mask = close < previous_close
    up_volume_sum = float(volume[up_mask].sum())
    down_volume_sum = float(volume[down_mask].sum())
    up_down_volume_ratio = (
        up_volume_sum / down_volume_sum
        if down_volume_sum > 0.0
        else float("nan")
    )
    up_day_count = int(up_mask.sum())
    down_day_count = int(down_mask.sum())

    pullback = work.loc[peak_position + 1:signal_position]
    pullback_volume = pullback["volume_shares"].astype(float)
    up_volume = volume[up_mask]
    pullback_volume_ratio = (
        float(pullback_volume.mean()) / float(up_volume.mean())
        if not pullback_volume.empty
        and not up_volume.empty
        and float(up_volume.mean()) > 0.0
        else float("nan")
    )
    split = max(1, len(pullback_volume) // 2)
    first_half = pullback_volume.iloc[:split]
    second_half = pullback_volume.iloc[split:]
    pullback_volume_contracting = bool(
        not second_half.empty
        and float(second_half.mean()) <= float(first_half.mean())
    )

    all_volume = work["volume_shares"].astype(float)
    prior_volume_average = all_volume.shift(1).rolling(
        int(params["s1_volume_ma_period"]),
        min_periods=int(params["s1_volume_ma_period"]),
    ).mean()
    raw_close = work["close"].astype(float)
    raw_open = work["open"].astype(float)
    raw_pre_close = work["pre_close"].astype(float)
    decline_pct = (raw_pre_close - raw_close) / raw_pre_close * 100.0
    s1 = (
        (decline_pct >= float(params["s1_decline_pct"]))
        & (raw_close < raw_open)
        & (prior_volume_average > 0.0)
        & (all_volume >= prior_volume_average * float(params["s1_volume_ratio"]))
    )
    pullback_has_s1 = bool(s1.loc[peak_position + 1:signal_position].any())

    return WaveStructure(
        start_position=start_position,
        peak_position=peak_position,
        impulse_days=impulse_days,
        impulse_gain_pct=(peak_price / start_price - 1.0) * 100.0,
        up_volume_sum=up_volume_sum,
        down_volume_sum=down_volume_sum,
        up_down_volume_ratio=up_down_volume_ratio,
        up_day_count=up_day_count,
        down_day_count=down_day_count,
        pullback_days=pullback_days,
        retracement_ratio=(peak_price - signal_close) / price_span,
        pullback_volume_ratio=pullback_volume_ratio,
        pullback_volume_contracting=pullback_volume_contracting,
        pullback_has_s1=pullback_has_s1,
    )


def _nullable_float(length: int) -> pd.Series:
    return pd.Series(np.nan, index=range(length), dtype=float)


def _nullable_int(length: int) -> pd.Series:
    return pd.Series(pd.NA, index=range(length), dtype="Int64")


def _compute_b1_v3(
    bars: pd.DataFrame,
    params: Mapping[str, Any],
) -> pd.DataFrame:
    work = bars.reset_index(drop=True)
    base = _compute_b1_v2(
        work,
        {name: params[name] for name in _V2_PARAM_NAMES},
    )
    length = len(work)
    volume = work["volume_shares"].astype(float)
    prior_five_volume = volume.shift(1).rolling(5, min_periods=5).mean()
    signal_volume_ratio = volume / prior_five_volume.replace(0.0, np.nan)
    signal_volume_contracted = signal_volume_ratio <= float(
        params["max_signal_volume_ratio"]
    )

    values: dict[str, pd.Series] = {
        "impulse_start_position": _nullable_int(length),
        "impulse_peak_position": _nullable_int(length),
        "peak_recency_days": _nullable_int(length),
        "impulse_days": _nullable_int(length),
        "impulse_gain_pct": _nullable_float(length),
        "up_volume_sum": _nullable_float(length),
        "down_volume_sum": _nullable_float(length),
        "up_down_volume_ratio": _nullable_float(length),
        "up_day_count": _nullable_int(length),
        "down_day_count": _nullable_int(length),
        "pullback_days": _nullable_int(length),
        "retracement_ratio": _nullable_float(length),
        "pullback_volume_ratio": _nullable_float(length),
        "recent_spike_direction_code": _nullable_int(length),
    }
    pullback_contracting = pd.Series(False, index=range(length), dtype="boolean")
    pullback_has_s1 = pd.Series(False, index=range(length), dtype="boolean")
    impulse_passed = pd.Series(False, index=range(length), dtype="boolean")
    pullback_passed = pd.Series(False, index=range(length), dtype="boolean")

    candidates = (
        base["strict_hit_4_of_4"].fillna(False)
        & base["small_positive_candle"].fillna(False)
        & base["no_s1_previous_10"].fillna(False)
        & signal_volume_contracted.fillna(False)
    )
    avg30 = volume.rolling(
        int(params["volume_ma_period"]),
        min_periods=1,
    ).mean().replace(0.0, np.nan)
    spike_ratio = volume / avg30
    direction = np.sign(
        work["continuous_close"].astype(float).diff()
    )

    for position in candidates.index[candidates]:
        wave = locate_wave(work, int(position), params)
        if wave is None:
            continue
        values["impulse_start_position"].loc[position] = wave.start_position
        values["impulse_peak_position"].loc[position] = wave.peak_position
        values["peak_recency_days"].loc[position] = (
            int(position) - wave.peak_position
        )
        values["impulse_days"].loc[position] = wave.impulse_days
        values["impulse_gain_pct"].loc[position] = wave.impulse_gain_pct
        values["up_volume_sum"].loc[position] = wave.up_volume_sum
        values["down_volume_sum"].loc[position] = wave.down_volume_sum
        values["up_down_volume_ratio"].loc[position] = wave.up_down_volume_ratio
        values["up_day_count"].loc[position] = wave.up_day_count
        values["down_day_count"].loc[position] = wave.down_day_count
        values["pullback_days"].loc[position] = wave.pullback_days
        values["retracement_ratio"].loc[position] = wave.retracement_ratio
        values["pullback_volume_ratio"].loc[position] = wave.pullback_volume_ratio
        pullback_contracting.loc[position] = wave.pullback_volume_contracting
        pullback_has_s1.loc[position] = wave.pullback_has_s1

        spike_window = spike_ratio.iloc[max(0, int(position) - 4):int(position) + 1]
        if not spike_window.empty and spike_window.notna().any():
            spike_position = int(spike_window.idxmax())
            values["recent_spike_direction_code"].loc[position] = int(
                direction.loc[spike_position]
            )

        impulse_passed.loc[position] = bool(
            wave.impulse_gain_pct >= float(params["min_impulse_gain_pct"])
            and np.isfinite(wave.up_down_volume_ratio)
            and wave.up_down_volume_ratio
            >= float(params["min_up_down_volume_ratio"])
            and wave.up_day_count - wave.down_day_count
            >= int(params["min_up_day_advantage"])
        )
        signal_above_start = bool(
            float(work.loc[position, "continuous_close"])
            > float(work.loc[wave.start_position, "continuous_low"])
        )
        pullback_passed.loc[position] = bool(
            float(params["min_retracement_ratio"])
            <= wave.retracement_ratio
            <= float(params["max_retracement_ratio"])
            and np.isfinite(wave.pullback_volume_ratio)
            and wave.pullback_volume_ratio
            <= float(params["max_pullback_volume_ratio"])
            and wave.pullback_volume_contracting
            and not wave.pullback_has_s1
            and signal_above_start
        )

    entry_hit = (
        candidates
        & impulse_passed.fillna(False)
        & pullback_passed.fillna(False)
    ).astype("boolean")
    score = scoring.b1_v3_score(
        impulse_gain_pct=values["impulse_gain_pct"],
        peak_recency_days=values["peak_recency_days"],
        up_down_volume_ratio=values["up_down_volume_ratio"],
        pullback_volume_ratio=values["pullback_volume_ratio"],
        retracement_ratio=values["retracement_ratio"],
        j_value=base["j_value"],
    )

    base_columns = base.drop(columns=["entry_hit", "score_0_100"])
    return base_columns.assign(
        **values,
        pullback_volume_contracting=pullback_contracting,
        pullback_has_s1=pullback_has_s1,
        signal_volume_ratio_vs_prior_5=signal_volume_ratio.astype(float),
        signal_volume_contracted=signal_volume_contracted.fillna(False).astype(
            "boolean"
        ),
        impulse_structure_passed=impulse_passed,
        pullback_structure_passed=pullback_passed,
        entry_hit=entry_hit,
        score_0_100=score.astype(float),
    )


_BASE_OUTPUT_COLUMNS = tuple(
    column
    for column in B1_V2.output_columns
    if column.name not in {"entry_hit", "score_0_100"}
)


B1_V3 = FactorDefinition(
    name="zg.b1",
    version="3.0.1",
    description="结构化 B1 v3：第一波主升后缩量回踩的 B1 准备信号",
    params=(
        *B1_V2.params,
        FactorParam("peak_lookback", 15, "int", "阶段高点回看"),
        FactorParam("trough_lookback", 20, "int", "阶段低点回看"),
        FactorParam("min_pullback_days", 2, "int", "最少回踩日"),
        FactorParam("max_pullback_days", 10, "int", "最多回踩日"),
        FactorParam("min_impulse_days", 5, "int", "最少主升日"),
        FactorParam("min_impulse_gain_pct", 12.0, "number", "最小主升涨幅"),
        FactorParam(
            "min_up_down_volume_ratio",
            1.20,
            "number",
            "最小阳阴量比",
        ),
        FactorParam("min_up_day_advantage", 1, "int", "最少阳线数量优势"),
        FactorParam("min_retracement_ratio", 0.15, "number", "最小回撤比例"),
        FactorParam("max_retracement_ratio", 0.50, "number", "最大回撤比例"),
        FactorParam(
            "max_pullback_volume_ratio",
            0.70,
            "number",
            "最大回踩量比",
        ),
        FactorParam(
            "max_signal_volume_ratio",
            1.0,
            "number",
            "信号量相对前五日上限",
        ),
    ),
    required_columns=tuple(
        dict.fromkeys(
            (*B1_V2.required_columns, "continuous_high", "continuous_low")
        )
    ),
    min_lookback=B1_V2.min_lookback,
    output_columns=(
        *_BASE_OUTPUT_COLUMNS,
        FactorOutputColumn("impulse_start_position", "int", "missing_input"),
        FactorOutputColumn("impulse_peak_position", "int", "missing_input"),
        FactorOutputColumn("peak_recency_days", "int", "missing_input"),
        FactorOutputColumn("impulse_days", "int", "missing_input"),
        FactorOutputColumn("impulse_gain_pct", "float", "missing_input"),
        FactorOutputColumn("up_volume_sum", "float", "missing_input"),
        FactorOutputColumn("down_volume_sum", "float", "missing_input"),
        FactorOutputColumn("up_down_volume_ratio", "float", "missing_input"),
        FactorOutputColumn("up_day_count", "int", "missing_input"),
        FactorOutputColumn("down_day_count", "int", "missing_input"),
        FactorOutputColumn("pullback_days", "int", "missing_input"),
        FactorOutputColumn("retracement_ratio", "float", "missing_input"),
        FactorOutputColumn("pullback_volume_ratio", "float", "missing_input"),
        FactorOutputColumn(
            "recent_spike_direction_code",
            "int",
            "missing_input",
        ),
        FactorOutputColumn("pullback_volume_contracting", "bool", "never"),
        FactorOutputColumn("pullback_has_s1", "bool", "never"),
        FactorOutputColumn(
            "signal_volume_ratio_vs_prior_5",
            "float",
            "warmup",
        ),
        FactorOutputColumn("signal_volume_contracted", "bool", "never"),
        FactorOutputColumn("impulse_structure_passed", "bool", "never"),
        FactorOutputColumn("pullback_structure_passed", "bool", "never"),
        FactorOutputColumn("entry_hit", "bool", "never"),
        FactorOutputColumn("score_0_100", "float", "missing_input"),
    ),
    compute=_compute_b1_v3,
)

register(B1_V3)
