# 回测 P0 质量加固实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 让 A 股日频回测满足无同周期前视、动态历史股票池、真实价格账户、完整交易胜率和严格样本外验证的最低标准。

**架构：** 保留现有因子注册和事件引擎。行情层继续同时提供真实价格与 point-in-time 连续价格；订单、现金和持仓只使用真实价格，公司行动通过独立事件流更新账户。研究层把信号事件、完整交易 episode 和有限资金组合分离。

**技术栈：** Python 3、pandas、DuckDB、Pydantic、pytest、Tushare Pro。

---

## 文件结构

- 修改 `core/quant/strategy/models.py`：保留旧配置解析兼容性，并标记研究级成交约束。
- 修改 `core/quant/service.py`：执行入口拒绝完整日线 `same_close`。
- 修改 `core/quant/research/matrix.py`：生成 next-open 策略矩阵和新版本输出。
- 修改 `core/quant/data/tushare_provider.py`：拉取 L/D/P 股票和实施分红送转。
- 修改 `core/quant/data/schema.py`：持久化公司行动数据。
- 修改 `core/quant/data/sync_service.py`：同步历史证券和公司行动。
- 修改 `core/quant/data/universe.py`：按交易日判断历史主板资格。
- 修改 `core/quant/data/repository.py`：装配动态资格并提供公司行动事件。
- 新建 `core/quant/engine/corporate_actions.py`：标准化分红送转并驱动账户更新。
- 修改 `core/quant/engine/portfolio.py`：处理现金红利、送转股和待上市股份。
- 修改 `core/quant/engine/backtest.py`：初始净值、公司行动时序和部分成交余量。
- 修改 `core/quant/engine/broker.py`、`constraints.py`、`costs.py`、`contracts.py`：容量和部分成交。
- 修改 `core/quant/analytics/metrics.py`：完整交易 episode 指标。
- 修改 `core/quant/analytics/optimizer.py`：冻结测试集并生成逐窗口 OOS 选择。
- 修改 `config/quant/defaults.json`：非零基础滑点和成交量参与率。
- 新增或修改对应的 `tests/quant/**` 测试。

### 任务 1：禁止完整日线同收盘成交

**文件：**
- 修改：`core/quant/strategy/models.py`
- 修改：`core/quant/research/matrix.py`
- 修改：`config/quant/strategies/*_v2.json`
- 测试：`tests/quant/strategy/test_models.py`
- 测试：`tests/quant/research/test_matrix.py`

- [x] **步骤 1：编写失败测试**

```python
def test_service_rejects_same_close_for_new_backtests():
    with pytest.raises(ValueError, match="same_close"):
        service.execute_backtest(legacy_same_close_strategy)

def test_legacy_same_close_snapshot_remains_parseable():
    assert ExecutionSpec.model_validate(
        {"signal_at": "close", "fill_at": "same_close"}
    ).fill_at == "same_close"

def test_matrix_uses_next_open():
    assert all(item.execution.fill_at == "next_open" for item in strategy_matrix())
```

- [x] **步骤 2：确认失败**

运行：`pytest tests/quant/strategy/test_models.py tests/quant/research/test_matrix.py -q`

预期：旧实现仍接受 `same_close`，矩阵仍生成 `same_close`。

- [x] **步骤 3：最小实现**

保留 `ExecutionSpec` 对历史 `same_close` 快照的解析能力，但在新回测执行入口明确拒绝该配置并给出前视风险提示；把 v2 策略和矩阵改为 `next_open`。指标仍在连续价格上计算；订单使用下一交易日真实 `open`，组合估值使用真实 `close`。

- [x] **步骤 4：验证通过**

运行：`pytest tests/quant/strategy/test_models.py tests/quant/research/test_matrix.py tests/quant/integration/test_end_to_end.py -q`

- [x] **步骤 5：提交**

```powershell
git add core/quant/strategy/models.py core/quant/research/matrix.py config/quant/strategies tests/quant
git commit -m "fix: 消除日线同收盘前视成交"
```

### 任务 2：动态历史主板股票池

**文件：**
- 修改：`core/quant/data/tushare_provider.py`
- 修改：`core/quant/data/sync_service.py`
- 修改：`core/quant/data/universe.py`
- 修改：`core/quant/data/repository.py`
- 测试：`tests/quant/data/test_provider.py`
- 测试：`tests/quant/data/test_universe.py`
- 测试：`tests/quant/data/test_repository.py`

- [x] **步骤 1：编写失败测试**

```python
def test_stock_basic_fetches_listed_delisted_and_paused():
    frame = provider.stock_basic()
    assert set(fake_client.stock_basic_statuses) == {"L", "D", "P"}
    assert set(frame["list_status"]) == {"L", "D", "P"}

def test_historical_entry_eligibility_uses_list_and_delist_dates():
    assert historical_eligible(master_row, date(2018, 1, 2))
    assert not historical_eligible(master_row, date(2024, 1, 2))
```

- [x] **步骤 2：确认失败**

运行：`pytest tests/quant/data/test_provider.py tests/quant/data/test_universe.py tests/quant/data/test_repository.py -q`

- [x] **步骤 3：最小实现**

`stock_basic()` 分别请求 L、D、P 并去重。新增：

```python
def historical_eligible(row: Mapping[str, Any], trade_date: date) -> bool:
    return (
        is_mainboard(row["ts_code"], row["market"], row["exchange"])
        and row["list_date"] <= trade_date
        and (row.get("delist_date") is None or trade_date < row["delist_date"])
    )
```

`entry_eligibility` 按每个代码的证券主数据和交易日判断，不再使用当前静态 code set，也不再用当前名称/ST 状态排除整段历史；历史 ST 继续使用名称区间。

- [x] **步骤 4：验证通过**

运行：`pytest tests/quant/data -q`

- [x] **步骤 5：提交**

```powershell
git add core/quant/data tests/quant/data
git commit -m "fix: 按历史日期构建主板股票池"
```

### 任务 3：公司行动数据与真实账户

**文件：**
- 修改：`core/quant/data/tushare_provider.py`
- 修改：`core/quant/data/schema.py`
- 修改：`core/quant/data/sync_service.py`
- 修改：`core/quant/data/repository.py`
- 新建：`core/quant/engine/corporate_actions.py`
- 修改：`core/quant/engine/portfolio.py`
- 修改：`core/quant/engine/backtest.py`
- 测试：`tests/quant/data/test_provider.py`
- 新建：`tests/quant/engine/test_corporate_actions.py`
- 修改：`tests/quant/engine/test_backtest.py`

- [x] **步骤 1：编写失败测试**

```python
def test_cash_dividend_is_credited_on_pay_date():
    portfolio = Portfolio(100_000)
    portfolio.positions["600000.SH"] = Position(shares=1000, cost_amount=10_000)
    portfolio.apply_corporate_action(CashDividend("600000.SH", date(2024, 6, 10), 0.2))
    assert portfolio.cash == pytest.approx(100_200)

def test_stock_dividend_is_valued_on_ex_date_and_sellable_on_list_date():
    portfolio.apply_corporate_action(StockDividend("600000.SH", ex_date, list_date, 0.2))
    assert portfolio.positions["600000.SH"].pending_shares == 200
    assert portfolio.positions["600000.SH"].shares == 1000
```

- [x] **步骤 2：确认失败**

运行：`pytest tests/quant/engine/test_corporate_actions.py tests/quant/engine/test_backtest.py -q`

- [x] **步骤 3：数据与事件实现**

新增 `raw_dividend` 表，仅保留 `div_proc=实施` 的最终记录，并按 `(ts_code, ex_date, record_date)` 去重。字段包括 `stk_div`、`cash_div`、`cash_div_tax`、`record_date`、`ex_date`、`pay_date`、`div_listdate` 和 `imp_ann_date`。

`CorporateActionBook` 在除权日前锁定登记日持仓权益：现金分红在 `pay_date` 入账；送转股份从 `ex_date` 起计入应收资产，在 `div_listdate` 转为可卖股份。现金默认使用 `cash_div`，缺失时使用 `cash_div_tax` 并在报告标记税务近似。

- [x] **步骤 4：真实价格账户**

回测成交、现金、平均成本、费用和组合估值统一使用 raw `open/close`。连续价格只传给因子和技术退出线。增加公司行动前后账户价值守恒测试。

- [x] **步骤 5：验证通过**

运行：`pytest tests/quant/data tests/quant/engine -q`

- [x] **步骤 6：提交**

```powershell
git add core/quant/data core/quant/engine tests/quant/data tests/quant/engine
git commit -m "feat: 增加公司行动与真实价格账户"
```

### 任务 4：完整交易 episode 与初始净值

**文件：**
- 修改：`core/quant/analytics/metrics.py`
- 修改：`core/quant/engine/backtest.py`
- 修改：`core/quant/research/matrix.py`
- 测试：`tests/quant/analytics/test_metrics.py`
- 测试：`tests/quant/engine/test_backtest.py`

- [x] **步骤 1：编写失败测试**

```python
def test_partial_exits_form_one_episode():
    episodes = build_trade_episodes([buy_200, sell_100_profit, sell_100_loss])
    assert len(episodes) == 1
    assert episodes[0].net_pnl == pytest.approx(expected_total)

def test_equity_curve_starts_with_initial_capital():
    result = engine.run(no_signals)
    assert result.equity_curve.iloc[0]["equity"] == 1_000_000
```

- [x] **步骤 2：确认失败**

运行：`pytest tests/quant/analytics/test_metrics.py tests/quant/engine/test_backtest.py -q`

- [x] **步骤 3：最小实现**

新增 `TradeEpisode`，同一代码从持仓 0 到首次买入开始，直到持仓重新归零结束；合并全部买卖费用与净损益。指标新增 `episode_count`、`episode_win_rate`、Wilson 下界、episode 盈利因子、平均盈亏比和持有期。旧 `trade_count` 明确重命名展示为 `lot_fragment_count`。

净值曲线在首个市场日处理前插入 `initial_capital` 基准点，收益、回撤和费用覆盖首日。

- [x] **步骤 4：验证通过**

运行：`pytest tests/quant/analytics tests/quant/engine -q`

- [x] **步骤 5：提交**

```powershell
git add core/quant/analytics core/quant/engine/backtest.py core/quant/research/matrix.py tests/quant
git commit -m "fix: 以完整交易周期统计策略胜率"
```

### 任务 5：修复 walk-forward 测试泄漏

**文件：**
- 修改：`core/quant/analytics/optimizer.py`
- 测试：`tests/quant/analytics/test_optimizer.py`

- [x] **步骤 1：编写失败测试**

```python
def test_test_scores_cannot_change_selected_params():
    first = walk_forward_deploy(evaluate_with_test_variant_a, space, dates)
    second = walk_forward_deploy(evaluate_with_test_variant_b, space, dates)
    assert [x.selected_params for x in first.windows] == [x.selected_params for x in second.windows]
```

- [x] **步骤 2：确认失败**

运行：`pytest tests/quant/analytics/test_optimizer.py -q`

- [x] **步骤 3：最小实现**

每个窗口只根据该窗口的训练和验证结果选一个参数，冻结后运行紧随其后的测试段。测试结果只进入 `OOSWindowResult`，不参与参数排序；最终按日期拼接所有 OOS 段。删除或改写按 `test_score_mean` 排序的 `select_robust` 行为。

- [x] **步骤 4：验证通过**

运行：`pytest tests/quant/analytics/test_optimizer.py tests/quant/analytics/test_walk_forward.py -q`

- [x] **步骤 5：提交**

```powershell
git add core/quant/analytics/optimizer.py tests/quant/analytics
git commit -m "fix: 隔离walk-forward测试集"
```

### 任务 6：非零滑点与成交量容量

**文件：**
- 修改：`core/quant/contracts.py`
- 修改：`core/quant/engine/costs.py`
- 修改：`core/quant/engine/broker.py`
- 修改：`core/quant/engine/backtest.py`
- 修改：`config/quant/defaults.json`
- 测试：`tests/quant/engine/test_broker.py`
- 测试：`tests/quant/engine/test_backtest.py`

- [x] **步骤 1：编写失败测试**

```python
def test_fill_is_capped_by_volume_participation():
    decision = broker.execute(order_for_10_000, bar_with_volume_20_000, portfolio)
    assert decision.fill.quantity == 2000
    assert decision.remaining_quantity == 8000

def test_base_configuration_has_nonzero_slippage():
    assert CostModel.load_defaults().slippage_rate > 0
```

- [x] **步骤 2：确认失败**

运行：`pytest tests/quant/engine/test_broker.py tests/quant/engine/test_backtest.py -q`

- [x] **步骤 3：最小实现**

`CostModel` 增加 `max_volume_participation=0.10`，基础滑点设为 `0.001`。订单最多成交当日成交量的 10%，向下取整到 100 股；普通入场余量取消，持久风险卖单保留余量到下一交易日。报告保存两个参数。

- [x] **步骤 4：验证通过**

运行：`pytest tests/quant/engine tests/quant/integration -q`

- [x] **步骤 5：提交**

```powershell
git add core/quant/contracts.py core/quant/engine config/quant/defaults.json tests/quant
git commit -m "feat: 增加滑点与成交容量约束"
```

### 任务 7：数据补齐、全量验证与可信基线

**文件：**
- 修改：`core/quant/analytics/report.py`
- 修改：`core/quant/research/matrix.py`
- 新建输出：`research/backtests/2026-08-29-p0-next-open-matrix/`
- 测试：相关全套测试

- [x] **步骤 1：同步元数据与公司行动**

运行：

```powershell
python -m scripts.quant_sync metadata
python -m scripts.quant_sync corporate-actions --start 20160101 --end 20260827
```

预期：security master 同时包含 L/D/P；公司行动同步完成且质量审计无阻断项。

- [x] **步骤 2：运行量化测试**

运行：`pytest tests/quant -q`

预期：全部通过。

- [x] **步骤 3：运行完整后端与前端回归**

运行：

```powershell
pytest -q
Set-Location web
npm test -- --run
npm run build
```

预期：后端、前端测试通过，生产构建成功。

- [x] **步骤 4：重跑可信矩阵**

运行：

```powershell
python -m core.quant.research.matrix --output research/backtests/2026-08-29-p0-next-open-matrix
```

输出报告明确列出 next-open、动态股票池、真实账户、公司行动、滑点、容量和 episode 胜率，并将旧矩阵标记为工程基线。

- [x] **步骤 5：结果完整性检查并提交**

```powershell
git diff --check
git add -A
git commit -m "feat: 建立可信A股日频回测基线"
```
