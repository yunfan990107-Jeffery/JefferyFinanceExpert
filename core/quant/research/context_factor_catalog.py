"""Frozen D2 market and industry factor research budget."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class FactorLevel(str, Enum):
    MARKET = "market"
    INDUSTRY = "industry"


@dataclass(frozen=True)
class ContextFactor:
    factor_id: str
    source_column: str
    level: FactorLevel
    thesis: str
    expected_direction: str = "high"
    version: str = "context-factor.v1"


FACTORS = (
    ContextFactor("M1", "market_distance_ma20", FactorLevel.MARKET, "市场等权指数高于MA20"),
    ContextFactor("M2", "market_ma20_slope_5d", FactorLevel.MARKET, "市场MA20斜率向上"),
    ContextFactor("M3", "above_ma20_ratio", FactorLevel.MARKET, "更多股票站上MA20"),
    ContextFactor("M4", "above_ma60_ratio", FactorLevel.MARKET, "更多股票站上MA60"),
    ContextFactor("M5", "amount_ratio_5d_20d", FactorLevel.MARKET, "市场成交活跃度上升"),
    ContextFactor("M6", "advancer_ratio", FactorLevel.MARKET, "上涨扩散更广"),
    ContextFactor("I1", "industry_excess_return_5d", FactorLevel.INDUSTRY, "行业五日相对强势"),
    ContextFactor("I2", "industry_excess_return_20d", FactorLevel.INDUSTRY, "行业二十日相对强势"),
    ContextFactor("I3", "positive_excess_days_10d", FactorLevel.INDUSTRY, "行业超额具有持续性"),
    ContextFactor("I4", "top_quintile_rank_days_10d", FactorLevel.INDUSTRY, "行业排名持续靠前"),
    ContextFactor("I5", "industry_above_ma20_ratio", FactorLevel.INDUSTRY, "行业内部趋势宽度更强"),
    ContextFactor("I6", "industry_amount_share_change_20d", FactorLevel.INDUSTRY, "行业成交份额提升"),
)


def validate_catalog(factors, *, require_budget: bool = True) -> None:
    factors = tuple(factors)
    ids = [factor.factor_id for factor in factors]
    columns = [factor.source_column for factor in factors]
    if len(ids) != len(set(ids)):
        raise ValueError("factor IDs must be unique")
    if len(columns) != len(set(columns)) or any(not value for value in columns):
        raise ValueError("source columns must be nonempty and unique")
    if any(factor.expected_direction not in {"high", "low"} for factor in factors):
        raise ValueError("direction must be high or low")
    if require_budget:
        market = sum(factor.level is FactorLevel.MARKET for factor in factors)
        industry = sum(factor.level is FactorLevel.INDUSTRY for factor in factors)
        if len(factors) != 12 or market != 6 or industry != 6:
            raise ValueError("registered budget requires six market and six industry factors")


validate_catalog(FACTORS)
