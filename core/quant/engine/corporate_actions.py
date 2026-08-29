"""Point-in-time corporate-action entitlements for raw-price accounts."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import pandas as pd

from core.quant.engine.portfolio import Portfolio


def _date(value: Any) -> date | None:
    if value is None or pd.isna(value):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    parsed = pd.to_datetime(value, errors="coerce")
    return None if pd.isna(parsed) else parsed.date()


def _number(value: Any) -> float | None:
    if value is None or pd.isna(value):
        return None
    return float(value)


@dataclass(frozen=True)
class CorporateAction:
    action_id: str
    ts_code: str
    record_date: date
    ex_date: date
    pay_date: date
    list_date: date
    cash_per_share: float
    stock_per_share: float
    uses_cash_tax_approximation: bool = False


@dataclass(frozen=True)
class CorporateActionEvent:
    """除权日计入账户并归属于持仓周期的经济权益。"""

    ts_code: str
    effective_date: date
    cash_amount: float
    stock_shares: int


@dataclass
class _Entitlement:
    action: CorporateAction
    base_shares: int
    cash_accrued: bool = False
    cash_settled: bool = False
    stock_accrued: bool = False
    stock_listed: bool = False
    event_emitted: bool = False

    @property
    def cash_amount(self) -> float:
        return self.base_shares * self.action.cash_per_share

    @property
    def stock_shares(self) -> int:
        return int(math.floor(self.base_shares * self.action.stock_per_share + 1e-9))


class CorporateActionBook:
    """Capture record-date rights and settle them on their actual dates."""

    def __init__(self, frame: pd.DataFrame | None = None) -> None:
        self._source = pd.DataFrame() if frame is None else frame.copy()
        self._actions = self._normalize(self._source)
        self._entitlements: dict[str, _Entitlement] = {}
        self.events: list[CorporateActionEvent] = []

    @property
    def uses_cash_tax_approximation(self) -> bool:
        return any(action.uses_cash_tax_approximation for action in self._actions)

    def fresh(self) -> "CorporateActionBook":
        return CorporateActionBook(self._source)

    @staticmethod
    def _normalize(frame: pd.DataFrame) -> list[CorporateAction]:
        actions: list[CorporateAction] = []
        if frame is None or frame.empty:
            return actions
        for index, row in frame.reset_index(drop=True).iterrows():
            record_date = _date(row.get("record_date"))
            ex_date = _date(row.get("ex_date"))
            if record_date is None or ex_date is None:
                continue
            pay_date = _date(row.get("pay_date")) or ex_date
            list_date = _date(row.get("div_listdate")) or ex_date
            cash = _number(row.get("cash_div"))
            tax_approx = cash is None
            if cash is None:
                cash = _number(row.get("cash_div_tax")) or 0.0
            total_stock = _number(row.get("stk_div"))
            if total_stock is None:
                total_stock = (
                    (_number(row.get("stk_bo_rate")) or 0.0)
                    + (_number(row.get("stk_co_rate")) or 0.0)
                )
            action_id = (
                f"{row.get('ts_code')}:{record_date.isoformat()}:"
                f"{ex_date.isoformat()}:{index}"
            )
            actions.append(
                CorporateAction(
                    action_id=action_id,
                    ts_code=str(row.get("ts_code")),
                    record_date=record_date,
                    ex_date=ex_date,
                    pay_date=pay_date,
                    list_date=list_date,
                    cash_per_share=max(float(cash), 0.0),
                    stock_per_share=max(float(total_stock), 0.0),
                    uses_cash_tax_approximation=tax_approx,
                )
            )
        return actions

    def capture_record_date(self, trade_date: date, portfolio: Portfolio) -> None:
        for action in self._actions:
            if action.record_date != trade_date or action.action_id in self._entitlements:
                continue
            position = portfolio.positions.get(action.ts_code)
            shares = position.shares if position is not None else 0
            if shares > 0:
                self._entitlements[action.action_id] = _Entitlement(action, shares)

    def on_day_start(self, trade_date: date, portfolio: Portfolio) -> None:
        for entitlement in self._entitlements.values():
            action = entitlement.action
            if trade_date >= action.ex_date:
                if (
                    not entitlement.event_emitted
                    and (
                        entitlement.cash_amount > 0
                        or entitlement.stock_shares > 0
                    )
                ):
                    self.events.append(
                        CorporateActionEvent(
                            ts_code=action.ts_code,
                            effective_date=action.ex_date,
                            cash_amount=entitlement.cash_amount,
                            stock_shares=entitlement.stock_shares,
                        )
                    )
                    entitlement.event_emitted = True
                if not entitlement.cash_accrued and entitlement.cash_amount > 0:
                    portfolio.accrue_cash_dividend(entitlement.cash_amount)
                    entitlement.cash_accrued = True
                if not entitlement.stock_accrued and entitlement.stock_shares > 0:
                    portfolio.accrue_stock_dividend(
                        action.ts_code, entitlement.stock_shares
                    )
                    entitlement.stock_accrued = True
            if (
                trade_date >= action.pay_date
                and entitlement.cash_accrued
                and not entitlement.cash_settled
            ):
                portfolio.settle_cash_dividend(entitlement.cash_amount)
                entitlement.cash_settled = True
            if (
                trade_date >= action.list_date
                and entitlement.stock_accrued
                and not entitlement.stock_listed
            ):
                portfolio.list_stock_dividend(
                    action.ts_code, entitlement.stock_shares
                )
                entitlement.stock_listed = True
