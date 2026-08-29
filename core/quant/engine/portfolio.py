"""组合账户：现金、持仓、成本与净值。

- 买入占用现金 = 成交额 + 费用；卖出回收现金 = 成交额 - 费用（印花税等）。
- T+1：当日买入股数记入 ``locked_shares``，下一交易日开盘前解锁
  （``on_new_trading_day``），由撮合引擎在每个交易日调用。
- 平均成本含交易费用，供相对成本亏损类退出规则使用。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from core.quant.contracts import Fill, OrderSide


@dataclass
class Position:
    """单只股票的持仓状态。"""

    shares: int = 0
    cost_amount: float = 0.0  # 含费用累计成本
    locked_shares: int = 0  # 当日买入、T+1 前不可卖
    last_buy_date: date | None = None
    pending_shares: int = 0  # 已除权、尚未上市的送转股份

    @property
    def total_shares(self) -> int:
        return self.shares + self.pending_shares

    @property
    def average_cost(self) -> float:
        """含费用平均成本价。"""
        return self.cost_amount / self.total_shares if self.total_shares > 0 else 0.0


@dataclass
class Portfolio:
    """现金 + 持仓的组合账户。"""

    initial_capital: float
    cash: float = field(init=False)
    positions: dict[str, Position] = field(default_factory=dict)
    current_date: date | None = None
    cash_receivable: float = 0.0

    def __post_init__(self) -> None:
        self.cash = float(self.initial_capital)

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    def on_new_trading_day(self, trade_date: date) -> None:
        """新交易日开盘前调用：解锁 T+1 锁定股数。"""
        self.current_date = trade_date
        for position in self.positions.values():
            position.locked_shares = 0

    # ------------------------------------------------------------------
    # 成交应用
    # ------------------------------------------------------------------

    def apply_fill(self, fill: Fill) -> None:
        if fill.side == OrderSide.BUY:
            self._apply_buy(fill)
        else:
            self._apply_sell(fill)

    def _apply_buy(self, fill: Fill) -> None:
        notional = fill.price * fill.quantity
        fees = fill.commission + fill.stamp_duty + fill.transfer_fee
        self.cash -= notional + fees
        position = self.positions.setdefault(fill.ts_code, Position())
        position.shares += fill.quantity
        position.cost_amount += notional + fees
        position.locked_shares += fill.quantity
        position.last_buy_date = fill.trade_date

    def _apply_sell(self, fill: Fill) -> None:
        notional = fill.price * fill.quantity
        fees = fill.commission + fill.stamp_duty + fill.transfer_fee
        self.cash += notional - fees
        position = self.positions.get(fill.ts_code)
        if position is None or position.shares < fill.quantity:
            raise ValueError(
                f"sell fill {fill.order_id} exceeds position for {fill.ts_code}"
            )
        avg = position.average_cost
        position.shares -= fill.quantity
        position.cost_amount = avg * position.shares
        position.locked_shares = max(
            position.locked_shares - fill.quantity, 0
        )
        if position.shares == 0:
            position.locked_shares = 0
            if position.pending_shares == 0:
                position.cost_amount = 0.0

    # ------------------------------------------------------------------
    # 公司行动
    # ------------------------------------------------------------------

    def accrue_cash_dividend(self, amount: float) -> None:
        self.cash_receivable += float(amount)

    def settle_cash_dividend(self, amount: float) -> None:
        settled = min(float(amount), self.cash_receivable)
        self.cash_receivable -= settled
        self.cash += settled

    def accrue_stock_dividend(self, ts_code: str, shares: int) -> None:
        if shares <= 0:
            return
        position = self.positions.setdefault(ts_code, Position())
        position.pending_shares += int(shares)

    def list_stock_dividend(self, ts_code: str, shares: int) -> None:
        position = self.positions.get(ts_code)
        if position is None or shares <= 0:
            return
        listed = min(int(shares), position.pending_shares)
        position.pending_shares -= listed
        position.shares += listed

    # ------------------------------------------------------------------
    # 估值
    # ------------------------------------------------------------------

    def market_value(self, close_prices: dict[str, float]) -> float:
        total = 0.0
        for ts_code, position in self.positions.items():
            price = close_prices.get(ts_code)
            if price is not None and position.total_shares > 0:
                total += price * position.total_shares
        return total

    def equity(self, close_prices: dict[str, float]) -> float:
        return self.cash + self.cash_receivable + self.market_value(close_prices)

    def position_summary(self) -> list[dict]:
        return [
            {
                "ts_code": code,
                "shares": position.shares,
                "average_cost": position.average_cost,
                "locked_shares": position.locked_shares,
                "pending_shares": position.pending_shares,
            }
            for code, position in sorted(self.positions.items())
            if position.total_shares > 0
        ]

    def max_concurrent_positions_seen(self) -> int:
        """当前持仓数（引擎在回测中自行记录历史最大值）。"""
        return sum(1 for p in self.positions.values() if p.total_shares > 0)


def equity_frame(rows: list[dict]) -> pd.DataFrame:
    """把逐日净值记录整理为 DataFrame。"""
    return pd.DataFrame(
        rows,
        columns=["trade_date", "cash", "market_value", "equity"],
    )
