"""Typed specifications for market context feature calculation."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MarketContextSpec:
    """Configuration for daily equal-weighted market context features."""

    version: str = "market.v1"
    percentile_window: int = 756
    percentile_min_periods: int = 252
    min_members: int = 100
    decline_threshold_pct: float = -5.0
    annualization: int = 252
