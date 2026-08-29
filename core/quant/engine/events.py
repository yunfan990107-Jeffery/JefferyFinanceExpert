"""事件与订单构造辅助。

订单/成交的核心数据结构冻结在 ``core.quant.contracts``（Q0）。本模块提供：
- 由信号构造入场/风险退出订单的辅助函数；
- 公司行动事件（v1 仅覆盖停牌与 ST 状态变化，随行情行传递）。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from core.quant.contracts import OrderRequest, OrderSide, Signal

_ORDER_COUNTER = {"value": 0}


def next_order_id(prefix: str = "ord") -> str:
    """进程内递增订单号；回测是确定性的，重复运行序号一致。"""
    _ORDER_COUNTER["value"] += 1
    return f"{prefix}-{_ORDER_COUNTER['value']:08d}"


def entry_order(
    signal: Signal,
    target_date: date,
    quantity: int,
    *,
    price_field: str = "open",
) -> OrderRequest:
    """普通入场订单：当日未成交即失效。"""
    if signal.side != OrderSide.BUY:
        raise ValueError("entry order requires a BUY signal")
    return OrderRequest(
        order_id=next_order_id(),
        ts_code=signal.ts_code,
        side=OrderSide.BUY,
        signal_date=signal.signal_date,
        target_date=target_date,
        quantity=quantity,
        persistent=False,
        reason=signal.reason,
        price_field=price_field,
    )


def risk_exit_order(
    signal: Signal,
    target_date: date,
    quantity: int,
    *,
    price_field: str = "open",
) -> OrderRequest:
    """风险退出订单：保持待卖状态，直到首个允许卖出的交易日。"""
    if signal.side != OrderSide.SELL:
        raise ValueError("risk exit order requires a SELL signal")
    return OrderRequest(
        order_id=next_order_id(),
        ts_code=signal.ts_code,
        side=OrderSide.SELL,
        signal_date=signal.signal_date,
        target_date=target_date,
        quantity=quantity,
        persistent=True,
        reason=signal.reason,
        price_field=price_field,
    )


@dataclass(frozen=True)
class CompanyAction:
    """公司行动事件（v1：停牌与 ST 区间进入/退出）。"""

    ts_code: str
    action_date: date
    kind: str  # "suspend" | "resume" | "st_enter" | "st_exit"

    def __post_init__(self) -> None:
        if self.kind not in ("suspend", "resume", "st_enter", "st_exit"):
            raise ValueError(f"unknown company action kind: {self.kind!r}")
