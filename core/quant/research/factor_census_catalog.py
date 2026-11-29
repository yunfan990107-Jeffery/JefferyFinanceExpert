"""Frozen D6 factor budget.

The catalog contains only primitive, point-in-time fields.  Failed composite
signals and their hand-written scores are deliberately excluded.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CensusFactor:
    factor_id: str
    source: str
    family: str
    kind: str = "cross_section"
    minimum_coverage: float = 0.20

    def __post_init__(self) -> None:
        if not self.factor_id or not self.source or not self.family:
            raise ValueError("factor fields must be nonempty")
        if self.kind not in {"cross_section", "industry", "style", "conditional"}:
            raise ValueError(f"unsupported factor kind: {self.kind}")
        if not 0 < self.minimum_coverage <= 1:
            raise ValueError("minimum coverage must be in (0, 1]")


def _factor(factor_id: str, family: str, *, source: str | None = None) -> CensusFactor:
    return CensusFactor(factor_id, source or factor_id, family)


def _style(factor_id: str, family: str = "style") -> CensusFactor:
    return CensusFactor(factor_id, factor_id, family, kind="style")


def _industry(factor_id: str, source: str) -> CensusFactor:
    return CensusFactor(factor_id, source, "industry", kind="industry")


def _conditional(factor_id: str, source: str, family: str) -> CensusFactor:
    return CensusFactor(
        factor_id,
        source,
        family,
        kind="conditional",
        minimum_coverage=0.02,
    )


FACTORS = (
    _factor("return_1", "return"),
    _factor("return_3", "return"),
    _factor("return_5", "return"),
    _factor("return_10", "return"),
    _factor("return_20", "return"),
    _factor("return_60", "return"),
    _factor("distance_ma5", "trend"),
    _factor("distance_ma20", "trend"),
    _factor("distance_ma60", "trend"),
    _factor("ma5_slope_5", "trend"),
    _factor("ma20_slope_5", "trend"),
    _factor("position_20", "trend"),
    _factor("position_60", "trend"),
    _factor("distance_high_20", "trend"),
    _factor("distance_high_60", "trend"),
    _factor("volume_vs_prior5", "activity"),
    _factor("volume_vs20", "activity"),
    _factor("amount_vs20", "activity"),
    _factor("turnover_rate_f", "activity"),
    _factor("turnover_vs20", "activity"),
    _factor("up_down_volume_10", "activity"),
    _factor("up_down_volume_20", "activity"),
    _factor("positive_volume_share_20", "activity"),
    _factor("volume_contraction_5_20", "activity"),
    _factor("range_pct", "candle"),
    _factor("gap_pct", "candle"),
    _factor("body_pct", "candle"),
    _factor("upper_shadow_ratio", "candle"),
    _factor("lower_shadow_ratio", "candle"),
    _factor("close_location", "candle"),
    _factor("volatility_20", "risk"),
    _factor("downside_volatility_20", "risk"),
    _factor("amihud_20", "risk"),
    _factor("limit_up_10", "memory"),
    _factor("days_since_limit_up", "memory"),
    _factor("s1_count_10", "memory"),
    _style("log_total_mv"),
    _style("log_liquidity"),
    _industry("industry_excess_return_5d", "industry_state.industry_excess_return_5d"),
    _industry("industry_excess_return_20d", "industry_state.industry_excess_return_20d"),
    _industry("industry_positive_excess_days_10d", "industry_state.positive_excess_days_10d"),
    _industry("industry_top_quintile_days_10d", "industry_state.top_quintile_rank_days_10d"),
    _industry("industry_above_ma20_ratio", "industry_state.industry_above_ma20_ratio"),
    _industry("industry_amount_share_change_20d", "industry_state.industry_amount_share_change_20d"),
    _conditional("j_value", "b1_v3.j_value", "zg"),
    _conditional("recent_volume_spike", "b1_v3.max_volume_ratio_30d_in_5d", "zg"),
    _conditional("signal_volume_ratio", "b1_v3.signal_volume_ratio_vs_prior_5", "zg"),
    _conditional("impulse_gain_pct", "b1_v3.impulse_gain_pct", "wave"),
    _conditional("wave_up_down_volume_ratio", "b1_v3.up_down_volume_ratio", "wave"),
    _conditional("retracement_ratio", "b1_v3.retracement_ratio", "wave"),
    _conditional("pullback_volume_ratio", "b1_v3.pullback_volume_ratio", "wave"),
    _conditional("brick_value", "brick.brick_value", "brick"),
    _conditional("brick_strength", "brick.strength", "brick"),
)


def validate_catalog(factors=FACTORS) -> None:
    ids = [factor.factor_id for factor in factors]
    if len(ids) != len(set(ids)):
        raise ValueError("factor IDs must be unique")
    forbidden = ("entry_hit", "score_0_100")
    offenders = [
        factor.factor_id
        for factor in factors
        if any(token in factor.source for token in forbidden)
    ]
    if offenders:
        raise ValueError(f"composite signal outputs are forbidden: {offenders}")


validate_catalog()

