import pytest
from pydantic import ValidationError

from core.research_models import Evidence, InvalidationRule, PriceRange, TradeAction


def test_price_range_rejects_reversed_bounds():
    with pytest.raises(ValidationError):
        PriceRange(low=102, high=98)


def test_trade_action_requires_reason_and_invalidation():
    with pytest.raises(ValidationError):
        TradeAction(
            action="initial_buy",
            price_range=PriceRange(low=98, high=102),
            triggers=["\u7f29\u91cf\u4f01\u7a33"],
            position_delta_pct=10,
            reasons=[],
            invalidation_conditions=[],
            confidence=0.76,
            horizon="medium",
            scope="general",
        )


def test_valid_trade_action_is_serializable():
    action = TradeAction(
        action="initial_buy",
        price_range=PriceRange(low=98, high=102),
        triggers=["\u7f29\u91cf\u4f01\u7a33"],
        position_delta_pct=10,
        reasons=[
            Evidence(
                kind="technical",
                summary="\u9ec4\u7ebf\u652f\u6491",
                source="daily_k",
                as_of="2026-08-04",
            )
        ],
        invalidation_conditions=[
            InvalidationRule(
                kind="price_below",
                description="\u6536\u76d8\u8fde\u7eed\u4e24\u65e5\u4f4e\u4e8e 94",
                threshold=94,
            )
        ],
        confidence=0.76,
        horizon="medium",
        scope="general",
    )

    assert action.model_dump()["price_range"] == {"low": 98.0, "high": 102.0}
