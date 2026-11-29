import pytest

from core.quant.research.signal_quality_catalog import (
    FEATURES,
    LOW_HEAT_FEATURES,
    SignalFeature,
    validate_catalog,
)


def test_catalog_freezes_twenty_features_and_five_score_members():
    assert len(FEATURES) == 20
    assert [item.feature_id for item in LOW_HEAT_FEATURES] == [
        "distance_ma60",
        "turnover_rate_f",
        "volatility20",
        "range_pct",
        "daily_return_pct",
    ]
    assert all(item.preferred_direction == "low" for item in LOW_HEAT_FEATURES)
    assert len({item.feature_id for item in FEATURES}) == 20


def test_catalog_rejects_invalid_or_duplicate_features():
    valid = SignalFeature("x", "derived", 5, "high", "price")
    with pytest.raises(ValueError, match="exactly 20"):
        validate_catalog((valid,))
    duplicate = tuple(
        SignalFeature(f"f{i}", "derived", 5, "high", "price")
        for i in range(19)
    ) + (SignalFeature("f0", "derived", 5, "high", "price"),)
    with pytest.raises(ValueError, match="unique"):
        validate_catalog(duplicate)


def test_feature_definition_rejects_unknown_direction_and_window():
    with pytest.raises(ValueError, match="direction"):
        SignalFeature("x", "derived", 5, "sideways", "price")
    with pytest.raises(ValueError, match="window"):
        SignalFeature("x", "derived", 0, "low", "price")
