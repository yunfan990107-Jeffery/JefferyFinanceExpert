"""Stable, implementation-independent contracts for quant modules."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Any, Mapping, Protocol, Sequence

from core.quant.errors import ContractError


STANDARD_BAR_COLUMNS = (
    "ts_code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "volume_shares",
    "amount_yuan",
    "adj_factor",
    "continuous_open",
    "continuous_high",
    "continuous_low",
    "continuous_close",
    "up_limit",
    "down_limit",
    "limit_status",
    "is_suspended",
    "is_st_approx",
    "is_tradable",
    "is_entry_eligible",
)

FACTOR_INDEX_COLUMNS = ("ts_code", "trade_date")


class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"


class OrderStatus(StrEnum):
    PENDING = "pending"
    FILLED = "filled"
    REJECTED = "rejected"
    EXPIRED = "expired"


class RejectReason(StrEnum):
    SUSPENDED = "suspended"
    LIMIT_LOCKED = "limit_locked"
    T_PLUS_ONE = "t_plus_one"
    INSUFFICIENT_CASH = "insufficient_cash"
    INSUFFICIENT_POSITION = "insufficient_position"
    INVALID_LOT = "invalid_lot"
    UNIVERSE_INELIGIBLE = "universe_ineligible"
    DATA_QUALITY = "data_quality"
    VOLUME_CAPACITY = "volume_capacity"


@dataclass(frozen=True)
class DataSnapshot:
    data_version: str
    start_date: date
    end_date: date
    universe_hash: str
    quality_hash: str


@dataclass(frozen=True)
class Signal:
    ts_code: str
    signal_date: date
    side: OrderSide
    score: float
    reason: str
    persistent: bool = False


@dataclass(frozen=True)
class OrderRequest:
    order_id: str
    ts_code: str
    side: OrderSide
    signal_date: date
    target_date: date
    quantity: int
    persistent: bool = False
    reason: str | None = None
    price_field: str = "open"


@dataclass(frozen=True)
class Fill:
    order_id: str
    ts_code: str
    side: OrderSide
    trade_date: date
    quantity: int
    price: float
    commission: float
    stamp_duty: float
    transfer_fee: float
    slippage: float
    reason: str | None = None


@dataclass(frozen=True)
class OrderDecision:
    status: OrderStatus
    fill: Fill | None = None
    reject_reason: RejectReason | None = None
    remaining_quantity: int = 0

    def __post_init__(self) -> None:
        if self.remaining_quantity < 0:
            raise ContractError("remaining_quantity cannot be negative")
        if self.status is OrderStatus.FILLED:
            if self.fill is None or self.reject_reason is not None:
                raise ContractError("FILLED decisions require only a fill")
            return

        if self.status is OrderStatus.REJECTED:
            if self.fill is not None or self.reject_reason is None:
                raise ContractError("REJECTED decisions require only a reject reason")
            return

        if (
            self.fill is not None
            or self.reject_reason is not None
            or self.remaining_quantity != 0
        ):
            raise ContractError(
                f"{self.status.name} decisions cannot carry a fill or reject reason"
            )


class ExperimentStore(Protocol):
    def begin_run(self, metadata: Mapping[str, Any]) -> str: ...

    def save_trades(
        self, run_id: str, rows: Sequence[Mapping[str, Any]]
    ) -> None: ...

    def save_equity(
        self, run_id: str, rows: Sequence[Mapping[str, Any]]
    ) -> None: ...

    def save_metrics(self, run_id: str, metrics: Mapping[str, float]) -> None: ...

    def finish_run(
        self, run_id: str, status: str, error: str | None = None
    ) -> None: ...
