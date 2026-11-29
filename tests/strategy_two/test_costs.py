from datetime import date
import importlib

import pytest

from core.quant.contracts import OrderSide
from core.quant.engine.costs import CostModel


def schedule():
    try:
        return importlib.import_module("core.strategy_two.costs").HistoricalCostSchedule
    except ModuleNotFoundError:
        pytest.fail("historical cost schedule is not implemented")


def test_stamp_duty_boundary_uses_actual_fill_date():
    costs = schedule()(CostModel(slippage_rate=0.001))
    assert costs.at(date(2023, 8, 25)).costs(OrderSide.SELL, 10, 1000).stamp_duty == 10
    assert costs.at(date(2023, 8, 28)).costs(OrderSide.SELL, 10, 1000).stamp_duty == 5
    assert costs.at(date(2020, 1, 2)).costs(OrderSide.BUY, 10, 1000).stamp_duty == 0


def test_transfer_boundary_and_unchanged_commission_slippage():
    original = CostModel(commission_rate=0.0003, slippage_rate=0.002)
    costs = schedule()(original)
    assert costs.at(date(2022, 4, 28)).transfer_fee_rate == 0.00002
    assert costs.at(date(2022, 4, 29)).transfer_fee_rate == 0.00001
    assert costs.at(date(2016, 1, 4)).commission_rate == original.commission_rate
    assert costs.at(date(2016, 1, 4)).slippage_rate == original.slippage_rate
    assert original.stamp_duty_rate == 0.0005


def test_schedule_rejects_unsupported_earlier_interval():
    with pytest.raises(ValueError, match="2016"):
        schedule()().at(date(2015, 12, 31))
