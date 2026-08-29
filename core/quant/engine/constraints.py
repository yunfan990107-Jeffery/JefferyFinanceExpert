"""A 股日线交易约束：T+1、整手、停牌、涨跌停、股票池资质与数据质量。

约束检查只看订单与当日行情行，不关心策略；被阻断返回拒单原因，可成交
返回 None。保守口径（设计书 §9.2）：
- 停牌不成交；
- 买入开盘价达到涨停 / 卖出开盘价达到跌停视为锁死，不成交；
- 价格或涨跌停数据缺失（数据质量门槛阻断）不成交。
"""
from __future__ import annotations

import math
from typing import Any

from core.quant.contracts import OrderSide, RejectReason

#: 判定锁死的相对容差（浮点价格比较）。
_PRICE_EPS = 1e-9


def check_bar_quality(bar: Any) -> RejectReason | None:
    """行情行基本质量：价格有限、涨跌停价有限。"""
    for column in ("open", "high", "low", "close"):
        value = bar.get(column)
        if value is None or not math.isfinite(float(value)):
            return RejectReason.DATA_QUALITY
    for column in ("up_limit", "down_limit"):
        value = bar.get(column)
        if value is None or not math.isfinite(float(value)):
            return RejectReason.DATA_QUALITY
    return None


def check_tradability(
    side: OrderSide,
    bar: Any,
    *,
    persistent: bool = False,
    quantity: int = 0,
    lot_size: int = 100,
    price_field: str = "open",
    position_shares: int | None = None,
) -> RejectReason | None:
    """订单对单日行情的可交易性检查（不含现金/持仓充足性，那由撮合器判断）。"""
    is_full_position_odd_lot = (
        side == OrderSide.SELL
        and position_shares is not None
        and quantity == position_shares
    )
    if quantity <= 0 or (
        quantity % lot_size != 0 and not is_full_position_odd_lot
    ):
        return RejectReason.INVALID_LOT

    if bool(bar.get("is_suspended")):
        return RejectReason.SUSPENDED

    quality = check_bar_quality(bar)
    if quality is not None:
        return quality

    limit_price_field = "close" if price_field.endswith("close") else "open"
    reference_price = float(bar[limit_price_field])
    if side == OrderSide.BUY:
        up_limit = float(bar["up_limit"])
        if reference_price >= up_limit * (1.0 - _PRICE_EPS):
            return RejectReason.LIMIT_LOCKED
        # 普通入场订单要求当日可入场资质；风险退出卖出不受限。
        if not persistent and not bool(bar.get("is_entry_eligible", False)):
            return RejectReason.UNIVERSE_INELIGIBLE
    else:
        down_limit = float(bar["down_limit"])
        if reference_price <= down_limit * (1.0 + _PRICE_EPS):
            return RejectReason.LIMIT_LOCKED
    return None


def sellable_shares(position_shares: int, locked_shares: int) -> int:
    """T+1 可卖股数 = 持仓 - 当日买入锁定。"""
    return max(position_shares - locked_shares, 0)
