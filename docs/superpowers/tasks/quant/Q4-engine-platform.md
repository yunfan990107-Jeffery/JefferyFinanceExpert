# Q4：A 股日线撮合引擎

> Q0 合并后可与 Q1-Q3、Q5 并行。引擎只处理内存行情、信号和账户，不连接 Tushare、DuckDB 或具体策略。

## 目标

实现 t 日收盘信号、t+1 开盘成交、T+1、100 股整手、停牌、涨跌停、费用、滑点、持仓、净值和风险退出。

## 文件所有权

- 创建：`core/quant/engine/__init__.py`
- 创建：`core/quant/engine/events.py`
- 创建：`core/quant/engine/costs.py`
- 创建：`core/quant/engine/constraints.py`
- 创建：`core/quant/engine/broker.py`
- 创建：`core/quant/engine/portfolio.py`
- 创建：`core/quant/engine/backtest.py`
- 创建：`tests/quant/engine/test_costs.py`
- 创建：`tests/quant/engine/test_constraints.py`
- 创建：`tests/quant/engine/test_broker.py`
- 创建：`tests/quant/engine/test_portfolio.py`
- 创建：`tests/quant/engine/test_backtest.py`
- 创建：`tests/quant/engine/test_no_lookahead.py`

禁止修改策略、因子、数据层、Q0 契约或正式 JSON。

## 核心接口

`costs.py`：

```python
@dataclass(frozen=True)
class CostConfig:
    commission_rate: float = 0.0003
    minimum_commission: float = 5.0
    stamp_duty_rate: float = 0.0005
    transfer_fee_rate: float = 0.00001
    slippage_rate: float = 0.0005

def calculate_costs(side: OrderSide, quantity: int, raw_price: float,
                    config: CostConfig) -> tuple[float, float, float, float, float]:
    """返回成交价、佣金、印花税、过户费、现金影响绝对值。"""
```

买入滑点提高价格，卖出滑点降低价格；佣金双边、最低 5 元；印花税只在卖出；过户费双边。

`portfolio.py`：

```python
@dataclass
class Position:
    ts_code: str
    quantity: int
    available_quantity: int
    cost_basis: float
    entry_date: date
    highest_close: float
    holding_days: int = 0

class Portfolio:
    cash: float
    positions: dict[str, Position]
    def apply_fill(self, fill: Fill) -> None: ...
    def roll_to_next_trade_date(self) -> None: ...
    def mark_to_market(self, trade_date: date, close_by_code: Mapping[str, float]) -> Mapping[str, float]: ...
```

`broker.py`：

```python
class DailyBroker:
    def execute(self, order: OrderRequest, bar: Mapping[str, object],
                portfolio: Portfolio) -> OrderDecision: ...
```

`backtest.py`：

```python
@dataclass(frozen=True)
class BacktestResult:
    trades: tuple[Mapping[str, object], ...]
    orders: tuple[Mapping[str, object], ...]
    equity: tuple[Mapping[str, object], ...]

class BacktestEngine:
    def run(self, trade_dates: Sequence[date], bars: pd.DataFrame,
            signals: Sequence[Signal], initial_cash: float) -> BacktestResult: ...
```

信号只允许在下一交易日及以后生成订单。普通买入未成交当日过期；`persistent=True` 的卖出信号保留到可卖日。

## 交易约束

- 买入数量向下取整到 100 股；不足 100 股拒绝 `INVALID_LOT`。
- 可用现金按含全部费用的金额检查。
- 当日买入数量直到下一交易日才进入 `available_quantity`。
- 停牌拒绝 `SUSPENDED`。
- `is_tradable=False` 时买卖均无法成交；`is_entry_eligible=False` 时买入拒绝 `UNIVERSE_INELIGIBLE`，但卖出仍可尝试。
- 买入开盘价达到 up_limit 且 `limit_status in {2,3}`，按保守模型拒绝。
- 卖出开盘价达到 down_limit 且 `limit_status in {5,6}`，按保守模型拒绝。
- 成交和估值只使用 raw open/close，不使用 continuous price。

## 风险退出

`constraints.py` 实现纯函数 `risk_exit_reasons(position, row, profile)`，支持：

- 连续 2 日 close < MA20。
- 成本亏损达到 7%。
- 浮盈达到 10% 后相对最高收盘回撤 10%。
- 持有 60 个交易日。
- `is_st_approx=True`。
- 砖型 `red_to_green=True`。
- 连续 2 日 close < MA5。

函数返回原因列表，不直接创建订单；BacktestEngine 将非空原因转为 persistent SELL Signal。

## TDD 任务

### 任务 1：费用

- [ ] 先写 `test_costs.py`：买卖滑点方向、最低佣金、卖出印花税、现金影响精确到分。
- [ ] 运行测试确认失败。
- [ ] 实现 `costs.py`，内部 Decimal 或统一 round-to-cent，测试锁定口径。
- [ ] 运行测试确认通过。

### 任务 2：约束和账户

- [ ] 先写 `test_constraints.py` 和 `test_portfolio.py`：整手、现金不足、T+1、持仓不足、ST、停牌、涨跌停、成本和可用数量。
- [ ] 运行测试确认失败。
- [ ] 实现 `constraints.py` 和 `portfolio.py`。
- [ ] 运行测试确认通过。

### 任务 3：Broker

- [ ] 先写 `test_broker.py`：正常成交生成 Q0 Fill；每种拒单产生精确 RejectReason；拒单不改变账户。
- [ ] 运行测试确认失败。
- [ ] 实现 `broker.py`。
- [ ] 运行测试确认通过。

### 任务 4：时间推进

- [ ] 在 `test_backtest.py` 构造 3 股票 60 日内存行情：t 日 BUY 只能 t+1 成交；同日 SELL 受 T+1；普通买单过期；跌停风险卖单保留；每日净值守恒。
- [ ] 在 `test_no_lookahead.py` 修改 t+1 后行情，断言 t 日订单意图不变；任何 fill_date 必须晚于 signal_date。
- [ ] 运行测试确认失败。
- [ ] 实现 `events.py` 和 `backtest.py`。
- [ ] 运行 `pytest tests/quant/engine -q`。
- [ ] 运行 `git diff --check`。
- [ ] 只提交本卡文件：`git commit -m "feat: 建立 A 股日线撮合引擎"`。

## 验收

- 引擎无网络和数据库依赖。
- 所有价格使用 raw price。
- T+1、涨跌停和持久风险卖单有明确测试。
- 相同输入产生完全相同结果。
