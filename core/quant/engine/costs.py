"""费用与滑点模型。

费用参数全部配置化并可完整持久化（``to_dict``），回测报告必须记录实际
采用值，不依赖代码中的隐式默认。默认模拟值来自 ``config/quant/defaults.json``。
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from core.quant.contracts import OrderSide

#: 默认参数文件位置（相对仓库根）。
DEFAULTS_PATH = Path(__file__).resolve().parents[3] / "config" / "quant" / "defaults.json"


@dataclass(frozen=True)
class TradeCosts:
    """一笔成交的费用明细（元）。"""

    commission: float
    stamp_duty: float
    transfer_fee: float

    @property
    def total(self) -> float:
        return self.commission + self.stamp_duty + self.transfer_fee


@dataclass(frozen=True)
class CostModel:
    """A 股日线费用与滑点模型。

    - 佣金 = max(佣金率 × 成交额, 最低佣金)，买卖双边。
    - 印花税仅卖出收取。
    - 过户费双边收取。
    - 滑点按成交方向调整成交价：买向上、卖向下。
    """

    commission_rate: float = 0.00025
    min_commission: float = 5.0
    stamp_duty_rate: float = 0.0005
    transfer_fee_rate: float = 0.00001
    slippage_rate: float = 0.0
    lot_size: int = 100
    max_volume_participation: float = 0.10

    def __post_init__(self) -> None:
        if self.commission_rate < 0 or self.stamp_duty_rate < 0 or self.transfer_fee_rate < 0:
            raise ValueError("fee rates must be non-negative")
        if self.min_commission < 0:
            raise ValueError("min_commission must be non-negative")
        if not 0.0 <= self.slippage_rate < 1.0:
            raise ValueError("slippage_rate must be in [0, 1)")
        if self.lot_size <= 0:
            raise ValueError("lot_size must be positive")
        if not 0.0 < self.max_volume_participation <= 1.0:
            raise ValueError("max_volume_participation must be in (0, 1]")

    def costs(self, side: OrderSide, price: float, quantity: int) -> TradeCosts:
        notional = price * quantity
        commission = max(notional * self.commission_rate, self.min_commission)
        stamp_duty = notional * self.stamp_duty_rate if side == OrderSide.SELL else 0.0
        transfer_fee = notional * self.transfer_fee_rate
        return TradeCosts(
            commission=round(commission, 2),
            stamp_duty=round(stamp_duty, 2),
            transfer_fee=round(transfer_fee, 2),
        )

    def fill_price(self, side: OrderSide, price: float) -> float:
        """按方向应用滑点后的成交价。"""
        if side == OrderSide.BUY:
            return round(price * (1.0 + self.slippage_rate), 4)
        return round(price * (1.0 - self.slippage_rate), 4)

    def to_dict(self) -> dict[str, float | int]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict) -> "CostModel":
        return cls(**payload)

    @classmethod
    def load_defaults(cls, path: str | Path | None = None) -> "CostModel":
        file_path = Path(path) if path is not None else DEFAULTS_PATH
        payload = json.loads(file_path.read_text(encoding="utf-8"))
        return cls(**payload)


def shares_for_target(
    capital: float, weight: float, price: float, lot_size: int = 100
) -> int:
    """按目标权重计算整手股数（向下取整到 lot 的倍数）。"""
    if price <= 0 or capital <= 0 or weight <= 0:
        return 0
    raw = capital * weight / price
    return int(raw // lot_size) * lot_size
