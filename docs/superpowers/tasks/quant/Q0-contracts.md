# Q0：量化平台共享契约基线

> 串行前置任务。完成并合并后，Q1-Q5 才能开始。只修改本卡列出的文件。

## 目标

建立跨数据、因子、策略、撮合和分析模块共同依赖的稳定类型、枚举、列规范、协议和测试夹具。不得实现 Tushare、DuckDB、具体因子或回测循环。

## 必读

- `docs/AI_CONTEXT.md`
- `docs/superpowers/specs/2026-08-27-tushare-quant-backtest-platform-design.md`
- `docs/superpowers/plans/2026-08-27-tushare-quant-backtest-platform.md`

## 文件所有权

- 创建：`core/quant/__init__.py`
- 创建：`core/quant/contracts.py`
- 创建：`core/quant/errors.py`
- 创建：`tests/quant/__init__.py`
- 创建：`tests/quant/conftest.py`
- 创建：`tests/quant/test_contracts.py`

禁止修改其他文件。

## 必需契约

`contracts.py` 使用标准库 dataclass、Enum、Protocol；不导入 DuckDB、Tushare、FastAPI 或现有业务模块。

```python
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Any, Mapping, Protocol, Sequence

STANDARD_BAR_COLUMNS = (
    "ts_code", "trade_date", "open", "high", "low", "close",
    "pre_close", "volume_shares", "amount_yuan", "adj_factor",
    "continuous_open", "continuous_high", "continuous_low",
    "continuous_close", "up_limit", "down_limit", "limit_status",
    "is_suspended", "is_st_approx", "is_tradable", "is_entry_eligible",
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

@dataclass(frozen=True)
class OrderDecision:
    status: OrderStatus
    fill: Fill | None = None
    reject_reason: RejectReason | None = None

class ExperimentStore(Protocol):
    def begin_run(self, metadata: Mapping[str, Any]) -> str: ...
    def save_trades(self, run_id: str, rows: Sequence[Mapping[str, Any]]) -> None: ...
    def save_equity(self, run_id: str, rows: Sequence[Mapping[str, Any]]) -> None: ...
    def save_metrics(self, run_id: str, metrics: Mapping[str, float]) -> None: ...
    def finish_run(self, run_id: str, status: str, error: str | None = None) -> None: ...
```

`errors.py` 定义：

```python
class QuantError(Exception):
    pass

class ContractError(QuantError):
    pass

class DataQualityError(QuantError):
    pass

class StrategyValidationError(QuantError):
    pass

class BacktestExecutionError(QuantError):
    pass
```

## TDD 步骤

- [ ] 在 `tests/quant/test_contracts.py` 先写测试：标准列没有重复项；枚举值固定；冻结 dataclass 不能修改；`OrderDecision` 的 FILLED 必须配 Fill、REJECTED 必须配原因。
- [ ] 运行 `pytest tests/quant/test_contracts.py -q`，确认因模块不存在而失败。
- [ ] 创建 `core/quant/` 包并实现上述契约；在 `OrderDecision.__post_init__` 校验状态与字段组合，不合法时抛 `ContractError`。
- [ ] 在 `tests/quant/conftest.py` 提供 `sample_bar_rows` fixture：3 只主板股票、至少 10 个交易日、包含停牌、涨停和跌停样本；只返回 Python list/dict，不依赖 DuckDB。
- [ ] 运行 `pytest tests/quant/test_contracts.py -q`，确认通过。
- [ ] 运行 `pytest tests/quant -q`，确认通过。
- [ ] 运行 `git diff --check`。
- [ ] 只提交本卡文件：

```powershell
git add core/quant/__init__.py core/quant/contracts.py core/quant/errors.py tests/quant/__init__.py tests/quant/conftest.py tests/quant/test_contracts.py
git commit -m "feat: 建立量化平台共享契约"
```

## 验收

- `contracts.py` 不依赖任何具体实现模块。
- 类型名称、字段名称与本卡完全一致。
- fixture 不访问网络和本地生产数据库。
- 提交中没有其他文件。

## 交付回复格式

```text
Q0 完成
commit: <hash>
tests: pytest tests/quant -q -> <结果>
files: <精确列表>
contract deviations: none
```
