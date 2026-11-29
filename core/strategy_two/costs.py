"""Dated mainboard statutory charges for the 2016+ research interval.

Commission (inclusive brokerage estimate), minimum commission and slippage
remain explicit experiment assumptions, not claimed statutory constants.
"""
from dataclasses import replace
from datetime import date

from core.quant.engine.costs import CostModel

SOURCES = {
    "stamp_single_side": "https://www.mof.gov.cn/zhengwuxinxi/caizhengxinwen/200809/t20080919_76432.htm",
    "stamp_half": "https://www.mof.gov.cn/jrttts/202308/t20230828_3904235.htm",
    "transfer_broker_implementation_notice": "https://www.xcsc.com/main/a/20220429/1022871784.shtml",
}


class HistoricalCostSchedule:
    def __init__(self, base: CostModel | None = None):
        self.base = CostModel.load_defaults() if base is None else base
        self._models = {}

    def at(self, fill_date: date) -> CostModel:
        if fill_date < date(2016, 1, 1):
            raise ValueError("only the 2016+ fee schedule is supported")
        stamp = 0.001 if fill_date < date(2023, 8, 28) else 0.0005
        transfer = 0.00002 if fill_date < date(2022, 4, 29) else 0.00001
        key = (stamp, transfer)
        if key not in self._models:
            self._models[key] = replace(self.base, stamp_duty_rate=stamp, transfer_fee_rate=transfer)
        return self._models[key]

    def to_dict(self):
        return dict(
            model="mainboard_dated_2016_v1", base=self.base.to_dict(),
            stamp=[dict(before="2023-08-28", sell_rate=0.001), dict(from_date="2023-08-28", sell_rate=0.0005)],
            transfer=[dict(before="2022-04-29", both_sides_rate=0.00002), dict(from_date="2022-04-29", both_sides_rate=0.00001)],
            sources=SOURCES,
        )
