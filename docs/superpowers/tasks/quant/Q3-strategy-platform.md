# Q3：策略规格与条件平台

> Q0 合并后可与 Q1、Q2、Q4、Q5 并行。不计算因子、不管理账户、不撮合订单。

## 目标

实现受版本控制的 Pydantic 策略规格、规范化 JSON 哈希、受限条件树、候选排序、退出配置和首批策略文件。禁止执行任意 Python 表达式。

## 文件所有权

- 创建：`core/quant/strategy/__init__.py`
- 创建：`core/quant/strategy/models.py`
- 创建：`core/quant/strategy/loader.py`
- 创建：`core/quant/strategy/evaluator.py`
- 创建：`config/quant/defaults.json`
- 创建：`config/quant/strategies/b1_v1.json`
- 创建：`config/quant/strategies/brick_strong_v1.json`
- 创建：`config/quant/strategies/double_up_five_v1.json`
- 创建：`config/quant/strategies/zg_combo_v1.json`
- 创建：`config/quant/strategies/zg_stock_search_v1.json`
- 创建：`config/quant/exit_profiles/trend_risk_v1.json`
- 创建：`config/quant/exit_profiles/brick_reversal_v1.json`
- 创建：`config/quant/exit_profiles/ma5_failure_v1.json`
- 创建：`tests/quant/strategy/test_models.py`
- 创建：`tests/quant/strategy/test_loader.py`
- 创建：`tests/quant/strategy/test_evaluator.py`
- 创建：`tests/quant/strategy/test_configs.py`

禁止修改其他工作包、requirements 和现有选股配置。

## 模型要求

`models.py` 定义：

```python
class FactorRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str
    version: str
    params: dict[str, JsonValue] = Field(default_factory=dict)

class LeafCondition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    field: str
    op: Literal["eq", "ne", "gt", "gte", "lt", "lte", "in"]
    value: JsonValue

class ConditionNode(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    all: tuple["Condition", ...] | None = None
    any: tuple["Condition", ...] | None = None
    not_: "Condition | None" = Field(default=None, alias="not")

    @model_validator(mode="after")
    def exactly_one_operator(self) -> "ConditionNode": ...

Condition = Annotated[LeafCondition | ConditionNode, Field(union_mode="left_to_right")]

class RankingSpec(BaseModel):
    field: str
    direction: Literal["asc", "desc"] = "desc"

class PortfolioSpec(BaseModel):
    max_positions: int = Field(ge=1)
    target_weight: float = Field(gt=0, le=1)

class ExecutionSpec(BaseModel):
    signal_at: Literal["close"] = "close"
    fill_at: Literal["next_open"] = "next_open"

class StrategySpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    strategy_id: str
    version: str
    universe: Literal["current_mainboard_non_st"]
    factors: tuple[FactorRef, ...]
    entry: Condition
    ranking: RankingSpec
    exit_profile: str
    portfolio: PortfolioSpec
    execution: ExecutionSpec

class ExitProfileSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    profile_id: str
    version: str
    any: tuple[LeafCondition, ...]

class SearchSpaceSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    search_id: str
    version: str
    base_strategy: str
    parameter_grid: dict[str, tuple[JsonValue, ...]]
```

校验：`strategy_id`、因子名和版本只允许字母、数字、点、下划线、连字符；因子引用不可重复；`max_positions * target_weight <= 1.0 + 1e-12`；条件树不能为空；递归深度最多 10；叶子数量最多 100。

## Loader 和 Evaluator

`loader.py` 提供：

```python
def load_strategy(path: Path) -> StrategySpec: ...
def load_exit_profile(path: Path) -> ExitProfileSpec: ...
def load_search_space(path: Path) -> SearchSpaceSpec: ...
def canonical_strategy_json(spec: StrategySpec) -> str: ...
def strategy_hash(spec: StrategySpec) -> str: ...
```

canonical JSON 使用排序键、UTF-8、紧凑分隔符；相同语义、不同 JSON 键顺序必须产生相同 SHA-256。

`evaluator.py` 提供：

```python
def evaluate_condition(frame: pd.DataFrame, condition: Condition) -> pd.Series: ...
def select_candidates(frame: pd.DataFrame, spec: StrategySpec) -> pd.DataFrame: ...
```

未知字段、类型不可比较或输出含 NA 时抛 `StrategyValidationError`；不得把 NA 当 False。候选按交易日分组，先过滤 entry，再按 ranking 稳定排序，分数相同时以 `ts_code` 升序打破平局，每日最多保留 `max_positions`。

## 配置要求

- `b1_v1.json`：`zg.b1.v1.compat_hit_4_of_5 == true`。
- `brick_strong_v1.json`：`zg.brick.v1.strong_entry_signal == true`。
- `double_up_five_v1.json`：`price_volume.double_up_five.v1.hit == true`。
- `zg_combo_v1.json`：双上五命中且 `composite_score >= 65`，按 composite_score 降序。
- `zg_stock_search_v1.json`：列出 B1/砖/双上五开关组合、组合阈值 `[55,65,75]`、止损 `[0.05,0.07,0.09]`、最大持有 `[20,40,60]`，供 Q5 枚举。
- 三个退出配置与设计规格第 9.4 节一致。
- `defaults.json` 包含：初始资金 1,000,000、最多 10 只、目标权重 0.1、佣金率 0.0003、最低佣金 5、卖出印花税 0.0005、过户费率 0.00001、滑点 0.0005。它们是可见模拟默认值，不是法规常量。

## TDD 任务

### 任务 1：模型

- [ ] 先写 `test_models.py`：合法最小策略通过；额外字段、空条件、两个逻辑操作同时存在、过深条件、重复因子和超配仓位失败。
- [ ] 运行测试确认失败。
- [ ] 实现 `models.py` 和 forward model rebuild。
- [ ] 运行测试确认通过。

### 任务 2：加载和哈希

- [ ] 先写 `test_loader.py`：不同键顺序哈希相同；参数变化哈希不同；非法 JSON 转为 `StrategyValidationError` 且包含文件路径。
- [ ] 运行测试确认失败。
- [ ] 实现 `loader.py`。
- [ ] 运行测试确认通过。

### 任务 3：条件树和排序

- [ ] 先写 `test_evaluator.py`：覆盖全部比较符、AND/OR/NOT、未知列、NA、每日独立 top-N 和 ts_code 平局。
- [ ] 运行测试确认失败。
- [ ] 实现 `evaluator.py`，禁止 `eval`、`query` 字符串和动态导入。
- [ ] 运行测试确认通过。

### 任务 4：正式配置

- [ ] 创建全部 JSON，并在 `test_configs.py` 分别用 `load_strategy`、`load_exit_profile`、`load_search_space` 校验对应目录/文件；断言双上五配置没有市值、MA20/60、换手率或涨停条件。
- [ ] 运行 `pytest tests/quant/strategy -q`。
- [ ] 运行 `git diff --check`。
- [ ] 只提交本卡文件：`git commit -m "feat: 建立配置化量化策略平台"`。

## 验收

- JSON 不可执行任意代码。
- 哈希稳定，配置均可加载。
- 每日候选排序确定性可复现。
- 双上五没有旧条件回流。
