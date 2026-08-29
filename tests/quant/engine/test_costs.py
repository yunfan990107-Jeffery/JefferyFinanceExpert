"""costs.py：费用模型、滑点与整手目标股数。"""
from __future__ import annotations

import pytest

from core.quant.contracts import OrderSide
from core.quant.engine.costs import (
    CostModel,
    shares_for_target,
    TradeCosts,
)


class TestCostModel:
    def test_defaults_file_loads(self):
        model = CostModel.load_defaults()
        assert model.commission_rate == 0.00025
        assert model.min_commission == 5.0
        assert model.stamp_duty_rate == 0.0005
        assert model.lot_size == 100
        assert model.slippage_rate > 0
        assert model.max_volume_participation == pytest.approx(0.10)

    def test_round_trip_dict(self):
        model = CostModel(slippage_rate=0.001)
        restored = CostModel.from_dict(model.to_dict())
        assert restored == model

    def test_min_commission_applied(self):
        model = CostModel(min_commission=5.0, commission_rate=0.00025)
        # 成交额 1000 元 × 0.00025 = 0.25 < 5，取最低佣金。
        costs = model.costs(OrderSide.BUY, 10.0, 100)
        assert costs.commission == 5.0

    def test_stamp_duty_sell_only(self):
        model = CostModel(stamp_duty_rate=0.0005)
        buy = model.costs(OrderSide.BUY, 10.0, 1000)
        sell = model.costs(OrderSide.SELL, 10.0, 1000)
        assert buy.stamp_duty == 0.0
        assert sell.stamp_duty == pytest.approx(5.0)

    def test_fill_price_slippage_direction(self):
        model = CostModel(slippage_rate=0.01)
        assert model.fill_price(OrderSide.BUY, 10.0) == pytest.approx(10.1)
        assert model.fill_price(OrderSide.SELL, 10.0) == pytest.approx(9.9)

    def test_invalid_params_rejected(self):
        with pytest.raises(ValueError):
            CostModel(slippage_rate=1.5)
        with pytest.raises(ValueError):
            CostModel(min_commission=-1.0)
        with pytest.raises(ValueError):
            CostModel(lot_size=0)
        with pytest.raises(ValueError):
            CostModel(max_volume_participation=0)


class TestSharesForTarget:
    def test_round_down_to_lot(self):
        # 资金 10000，权重 0.5，价 30 → 5000/30 = 166.6 股 → 100 股整手。
        assert shares_for_target(10000, 0.5, 30.0) == 100

    def test_zero_cases(self):
        assert shares_for_target(0, 0.5, 10.0) == 0
        assert shares_for_target(10000, 0.0, 10.0) == 0
        assert shares_for_target(10000, 0.5, 0.0) == 0
