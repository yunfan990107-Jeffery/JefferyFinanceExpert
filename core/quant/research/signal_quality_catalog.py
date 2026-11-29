"""Frozen D3 feature budget for signal-conditioned quality research."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SignalFeature:
    feature_id: str
    source: str
    window: int
    preferred_direction: str
    family: str

    def __post_init__(self) -> None:
        if not self.feature_id or not self.source or not self.family:
            raise ValueError("feature fields must be nonempty")
        if self.window < 1:
            raise ValueError("feature window must be positive")
        if self.preferred_direction not in {"high", "low"}:
            raise ValueError("preferred direction must be high or low")


FEATURES = (
    SignalFeature("return5", "adjusted_close", 5, "low", "extension"),
    SignalFeature("return10", "adjusted_close", 10, "low", "extension"),
    SignalFeature("return20", "adjusted_close", 20, "low", "extension"),
    SignalFeature("return60", "adjusted_close", 60, "low", "extension"),
    SignalFeature("distance_ma5", "adjusted_close", 5, "low", "extension"),
    SignalFeature("distance_ma20", "adjusted_close", 20, "low", "extension"),
    SignalFeature("distance_ma60", "adjusted_close", 60, "low", "extension"),
    SignalFeature("position20", "adjusted_close", 20, "low", "extension"),
    SignalFeature("volume_vs_prior5", "volume", 5, "low", "activity"),
    SignalFeature("amount_vs20", "amount", 20, "low", "activity"),
    SignalFeature("turnover_rate_f", "daily_basic", 1, "low", "activity"),
    SignalFeature("turnover_vs20", "daily_basic", 20, "low", "activity"),
    SignalFeature("up_down_volume10", "volume", 10, "low", "activity"),
    SignalFeature("daily_return_pct", "ohlc", 1, "low", "candle"),
    SignalFeature("range_pct", "ohlc", 1, "low", "candle"),
    SignalFeature("gap_pct", "ohlc", 1, "low", "candle"),
    SignalFeature("upper_shadow_ratio", "ohlc", 1, "high", "candle"),
    SignalFeature("close_location", "ohlc", 1, "low", "candle"),
    SignalFeature("volatility20", "return", 20, "low", "risk"),
    SignalFeature("limit_up_10", "limit_status", 10, "high", "memory"),
)

LOW_HEAT_IDS = (
    "distance_ma60",
    "turnover_rate_f",
    "volatility20",
    "range_pct",
    "daily_return_pct",
)


def validate_catalog(features=FEATURES) -> None:
    if len(features) != 20:
        raise ValueError("D3 catalog must contain exactly 20 features")
    ids = [item.feature_id for item in features]
    if len(set(ids)) != len(ids):
        raise ValueError("feature ids must be unique")
    missing = set(LOW_HEAT_IDS).difference(ids)
    if missing:
        raise ValueError(f"low-heat members must exist in catalog: {sorted(missing)}")


validate_catalog()
_BY_ID = {item.feature_id: item for item in FEATURES}
LOW_HEAT_FEATURES = tuple(_BY_ID[feature_id] for feature_id in LOW_HEAT_IDS)

CANDIDATE_IDS = ("low_heat_equal_weight", "ridge_return_rank")

