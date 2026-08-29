"""日线撮合器：支持次日开盘与信号日收盘模型。

- 信号在 t 收盘生成，订单在 t+1 开盘按 ``open``（含滑点）撮合。
- 停牌、涨跌停锁死、数据质量阻断、T+1、整手与现金/持仓充足性逐一检查。
- 撮合器只看订单、当日行情行与组合账户，不引用任何具体策略实现。
"""
from __future__ import annotations

import math
from typing import Any

from core.quant.contracts import (
    Fill,
    OrderDecision,
    OrderRequest,
    OrderSide,
    OrderStatus,
    RejectReason,
)
from core.quant.engine.constraints import check_tradability, sellable_shares
from core.quant.engine.costs import CostModel


class Broker:
    """对单日行情执行单笔订单的撮合器。"""

    def __init__(self, cost_model: CostModel):
        self.cost_model = cost_model

    def execute(
        self,
        order: OrderRequest,
        bar: Any,
        portfolio,
    ) -> OrderDecision:
        """撮合一笔订单；bar 为 None 表示当日无该证券行情。"""
        if bar is None:
            return OrderDecision(
                status=OrderStatus.REJECTED, reject_reason=RejectReason.DATA_QUALITY
            )

        position = (
            portfolio.positions.get(order.ts_code)
            if order.side == OrderSide.SELL
            else None
        )
        position_shares = position.shares if position is not None else None
        reason = check_tradability(
            order.side,
            bar,
            persistent=order.persistent,
            quantity=order.quantity,
            lot_size=self.cost_model.lot_size,
            price_field=order.price_field,
            position_shares=position_shares,
        )
        if reason is not None:
            return OrderDecision(status=OrderStatus.REJECTED, reject_reason=reason)

        volume = bar.get("volume_shares")
        if volume is None or not math.isfinite(float(volume)):
            return OrderDecision(
                status=OrderStatus.REJECTED,
                reject_reason=RejectReason.DATA_QUALITY,
            )
        capacity = int(
            float(volume) * self.cost_model.max_volume_participation
            // self.cost_model.lot_size
        ) * self.cost_model.lot_size
        if capacity <= 0:
            return OrderDecision(
                status=OrderStatus.REJECTED,
                reject_reason=RejectReason.VOLUME_CAPACITY,
            )

        executable_quantity = min(order.quantity, capacity)
        reference_price = float(bar[order.price_field])
        fill_price = self.cost_model.fill_price(order.side, reference_price)

        if order.side == OrderSide.BUY:
            costs = self.cost_model.costs(
                order.side, fill_price, executable_quantity
            )
            notional = fill_price * executable_quantity
            total_debit = notional + costs.total
            if portfolio.cash + 1e-9 < total_debit:
                return OrderDecision(
                    status=OrderStatus.REJECTED,
                    reject_reason=RejectReason.INSUFFICIENT_CASH,
                )
        else:
            shares = position_shares or 0
            locked = position.locked_shares if position is not None else 0
            if order.quantity > shares:
                return OrderDecision(
                    status=OrderStatus.REJECTED,
                    reject_reason=RejectReason.INSUFFICIENT_POSITION,
                )
            available = sellable_shares(shares, locked)
            if available <= 0:
                return OrderDecision(
                    status=OrderStatus.REJECTED,
                    reject_reason=RejectReason.T_PLUS_ONE,
                )
            executable_quantity = min(executable_quantity, available)
            costs = self.cost_model.costs(
                order.side, fill_price, executable_quantity
            )
            notional = fill_price * executable_quantity

        slippage_amount = round(
            (fill_price - reference_price) * executable_quantity, 2
        )
        fill = Fill(
            order_id=order.order_id,
            ts_code=order.ts_code,
            side=order.side,
            trade_date=bar["trade_date"],
            quantity=executable_quantity,
            price=fill_price,
            commission=costs.commission,
            stamp_duty=costs.stamp_duty,
            transfer_fee=costs.transfer_fee,
            slippage=slippage_amount,
            reason=order.reason,
        )
        return OrderDecision(
            status=OrderStatus.FILLED,
            fill=fill,
            remaining_quantity=order.quantity - executable_quantity,
        )
