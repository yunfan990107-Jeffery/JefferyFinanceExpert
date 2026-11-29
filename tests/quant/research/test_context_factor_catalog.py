import pytest

from core.quant.research.context_factor_catalog import (
    FACTORS,
    ContextFactor,
    FactorLevel,
    validate_catalog,
)


def test_catalog_is_the_registered_twelve_factor_budget():
    assert [factor.factor_id for factor in FACTORS] == [
        "M1", "M2", "M3", "M4", "M5", "M6",
        "I1", "I2", "I3", "I4", "I5", "I6",
    ]
    assert sum(f.level is FactorLevel.MARKET for f in FACTORS) == 6
    assert sum(f.level is FactorLevel.INDUSTRY for f in FACTORS) == 6
    assert len({f.source_column for f in FACTORS}) == 12
    assert all(f.expected_direction == "high" for f in FACTORS)


@pytest.mark.parametrize(
    "factors, message",
    [
        ((ContextFactor("M1", "x", FactorLevel.MARKET, "a"),
          ContextFactor("M1", "y", FactorLevel.INDUSTRY, "b")), "factor IDs"),
        ((ContextFactor("M1", "", FactorLevel.MARKET, "a"),), "source"),
        ((ContextFactor("M1", "x", FactorLevel.MARKET, "a", "sideways"),), "direction"),
    ],
)
def test_catalog_rejects_invalid_definitions(factors, message):
    with pytest.raises(ValueError, match=message):
        validate_catalog(factors, require_budget=False)
