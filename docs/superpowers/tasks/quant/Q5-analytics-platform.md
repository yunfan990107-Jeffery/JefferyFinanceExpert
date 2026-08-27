# Q5：回测分析与单股寻优

> Q0 合并后可与 Q1-Q4 并行。通过协议和纯数据结构工作，不连接 Tushare，不引用具体因子或 FastAPI。

## 目标

实现收益风险指标、交易统计、实验身份、JSON/Markdown 报告、3/1/1 年 walk-forward 和单股参数寻优，防止只按历史胜率选出过拟合策略。

## 文件所有权

- 创建：`core/quant/analytics/__init__.py`
- 创建：`core/quant/analytics/metrics.py`
- 创建：`core/quant/analytics/experiments.py`
- 创建：`core/quant/analytics/report.py`
- 创建：`core/quant/analytics/walk_forward.py`
- 创建：`core/quant/analytics/optimizer.py`
- 创建：`tests/quant/analytics/test_metrics.py`
- 创建：`tests/quant/analytics/test_experiments.py`
- 创建：`tests/quant/analytics/test_report.py`
- 创建：`tests/quant/analytics/test_walk_forward.py`
- 创建：`tests/quant/analytics/test_optimizer.py`

禁止修改 Q0 契约、数据库实现、引擎或策略配置。

## 核心接口

`metrics.py`：

```python
def equity_metrics(equity: pd.DataFrame, benchmark: pd.DataFrame | None = None,
                   periods_per_year: int = 252) -> dict[str, float]: ...

def trade_metrics(trades: pd.DataFrame) -> dict[str, float]: ...

def wilson_lower_bound(wins: int, total: int, z: float = 1.96) -> float: ...
```

`equity` 必需列为 `trade_date,equity,cash,market_value`；benchmark 必需 `trade_date,close`。实现总收益、年化收益、年化波动、Sharpe、Sortino、最大回撤、回撤持续时间、Calmar、资金利用率；benchmark 存在时增加超额收益、信息比率和胜出月份比例。无下行波动或零回撤时返回有限约定值并在测试锁定，不输出 inf。

`trade_metrics` 按完整开平仓配对统计交易次数、胜率、Wilson 置信下界、平均盈利、平均亏损、盈亏比、Profit Factor、期望收益、平均持有期和换手率。没有交易时所有计数为 0，无法定义的比率返回 0。

`experiments.py`：

```python
def run_identity(metadata: Mapping[str, JsonValue]) -> str: ...

class ExperimentRecorder:
    def __init__(self, store: ExperimentStore): ...
    def record(self, metadata: Mapping[str, JsonValue], result: object,
               metrics: Mapping[str, float]) -> str: ...
```

身份使用规范化 JSON SHA-256；Recorder 只能调用 Q0 `ExperimentStore` 协议。

`walk_forward.py`：

```python
@dataclass(frozen=True)
class WalkForwardWindow:
    train_start: date
    train_end: date
    validation_start: date
    validation_end: date
    test_start: date
    test_end: date

def build_windows(trade_dates: Sequence[date], train_years: int = 3,
                  validation_years: int = 1, test_years: int = 1,
                  step_years: int = 1) -> tuple[WalkForwardWindow, ...]: ...
```

窗口按实际交易日截取，互不重叠地划分 train/validation/test，向前滚动一年；不足完整 5 年不生成窗口。

`optimizer.py`：

```python
class CandidateRunner(Protocol):
    def __call__(self, params: Mapping[str, JsonValue], start: date,
                 end: date) -> Mapping[str, float]: ...

@dataclass(frozen=True)
class OptimizationResult:
    status: Literal["robust_candidate", "insufficient_evidence"]
    best_params: Mapping[str, JsonValue] | None
    candidates: tuple[Mapping[str, JsonValue], ...]

def optimize_stock(parameter_grid: Mapping[str, Sequence[JsonValue]],
                   windows: Sequence[WalkForwardWindow],
                   runner: CandidateRunner,
                   min_total_trades: int = 30,
                   min_test_trades_per_window: int = 8) -> OptimizationResult: ...
```

训练段枚举，验证段排序，锁定候选后才运行测试段。最终分数使用样本外指标：Calmar 30%、Profit Factor 25%、年化收益 20%、Wilson 胜率下界 15%、交易数量充分度 10%，再减去跨窗口得分标准差的 10%。各输入先裁剪到预设有限区间并归一化，避免单一异常值支配结果。

## 报告要求

`report.py` 提供 `build_report(metadata, metrics, trades, equity) -> dict` 和 `render_markdown(report) -> str`。报告首屏固定包含：

```text
survivorship_bias=current_listed_universe
historical_st_source=namechange_approx
daily_bar_fill_model=conservative_next_open
cost_parameters=<本次完整参数>
```

报告不得出现“保证盈利”“必胜”“胜率最高即可采用”等结论。

## TDD 任务

### 任务 1：指标

- [ ] 先写 `test_metrics.py`，用手算净值和 4 笔交易固定总收益、最大回撤、胜率、Profit Factor、持有期和 Wilson 下界。
- [ ] 运行测试确认失败。
- [ ] 实现 `metrics.py`，所有返回值必须有限。
- [ ] 运行测试确认通过。

### 任务 2：实验身份和报告

- [ ] 先写 `test_experiments.py`：metadata 键顺序不影响 run_identity；参数变化改变身份；Recorder 调用 fake store 的 begin/save/finish 顺序固定。
- [ ] 先写 `test_report.py`：四项偏差/模型声明始终存在；费用参数完整；JSON 可序列化；Markdown 不含承诺性措辞。
- [ ] 运行测试确认失败。
- [ ] 实现 `experiments.py` 和 `report.py`。
- [ ] 运行测试确认通过。

### 任务 3：Walk-forward

- [ ] 在 `test_walk_forward.py` 构造 2010-2020 交易日期，断言首个窗口为 3/1/1 年、窗口年度步进、段之间无重叠、少于 5 年返回空。
- [ ] 运行测试确认失败。
- [ ] 实现 `walk_forward.py`。
- [ ] 运行测试确认通过。

### 任务 4：单股寻优

- [ ] 在 `test_optimizer.py` 使用记录调用区间的 fake runner，断言测试段在候选锁定前从未调用；交易数不足返回 insufficient_evidence；高训练胜率但差测试表现不能胜出；稳定候选优先。
- [ ] 运行测试确认失败。
- [ ] 实现 `optimizer.py`，参数枚举顺序按键名和 JSON 值稳定排序。
- [ ] 运行 `pytest tests/quant/analytics -q`。
- [ ] 运行 `git diff --check`。
- [ ] 只提交本卡文件：`git commit -m "feat: 建立回测分析与单股寻优"`。

## 验收

- 测试集从不参与参数再训练。
- 证据不足不会输出最佳模式。
- 指标无 NaN/inf 泄漏到 JSON。
- 报告始终带数据和成交模型限制。

