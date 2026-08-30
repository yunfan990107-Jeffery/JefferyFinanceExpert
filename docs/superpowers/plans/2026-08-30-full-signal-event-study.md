# 全量信号事件研究实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 为现有十年策略矩阵增加无跨股票持仓限制的事件研究模式，并生成以完整闭合事件胜率为核心的研究产物。

**架构：** 正常组合回测保持默认行为。事件模式复用同一因子、退出规则、撮合与公司行动引擎，只覆盖入场资金语义：固定 10 万元名义金额、无限不同股票事件、同股持仓期间不重复开仓；矩阵层从完整持仓周期生成事件指标。

**技术栈：** Python、pandas、pytest、现有量化撮合引擎与研究矩阵。

---

### 任务 1：事件模式入场执行

**文件：**
- 修改：`core/quant/service.py`
- 测试：`tests/quant/integration/test_zg_exit_execution.py`

- [x] **步骤 1：编写失败测试**

构造最大持仓数为 1、同日两只股票均有信号的执行器；传入 `ignore_position_limit=True` 与 `fixed_entry_notional=100_000` 后，断言生成两笔买单且每笔数量按一手向下取整。另构造已有股票持仓，断言重复信号不会生成加仓单。

- [x] **步骤 2：运行测试验证失败**

运行：`.venv/Scripts/python.exe -m pytest tests/quant/integration/test_zg_exit_execution.py -q`

预期：`_SignalExecutor` 尚不接受事件研究参数。

- [x] **步骤 3：实现最少代码**

给 `_SignalExecutor.__init__` 增加仅供研究编排层使用的 `ignore_position_limit: bool = False`、`fixed_entry_notional: float | None = None`。默认路径保持原样；事件路径跳过跨股票持仓数检查，并按 `floor(notional / price / lot_size) * lot_size` 下单。已有同股持仓判断保持不变。

- [x] **步骤 4：运行测试验证通过**

运行：`.venv/Scripts/python.exe -m pytest tests/quant/integration/test_zg_exit_execution.py tests/quant/integration/test_end_to_end.py -q`

预期：全部通过。

- [x] **步骤 5：提交**

运行：`git add core/quant/service.py tests/quant/integration/test_zg_exit_execution.py && git commit -m "feat: 支持无持仓上限事件执行"`

### 任务 2：矩阵事件统计与命令入口

**文件：**
- 修改：`core/quant/research/matrix.py`
- 测试：`tests/quant/research/test_matrix.py`

- [x] **步骤 1：编写失败测试**

验证 `event_metrics` 对给定盈利、亏损和持平事件计算闭合事件数、胜率、平均/中位收益、盈亏因子和平均持有期；验证 `run_matrix`/CLI 接受 `mode="event"`，且事件模式使用无限持仓覆盖和固定名义金额。

- [x] **步骤 2：运行测试验证失败**

运行：`.venv/Scripts/python.exe -m pytest tests/quant/research/test_matrix.py -q`

预期：事件指标函数或 `mode` 参数不存在。

- [x] **步骤 3：实现最少代码**

增加 `portfolio` 与 `event` 两种模式。事件模式初始虚拟现金为 1 万亿元、单事件目标名义金额为 10 万元；输出 `signal_count`、`buy_event_count`、`closed_event_count`、`event_win_rate`、`event_win_rate_lower_bound`、`average_event_return`、`median_event_return`、`event_profit_factor`、`average_holding_days`。README 明确组合净值不参与事件研究排名。

- [x] **步骤 4：运行测试验证通过**

运行：`.venv/Scripts/python.exe -m pytest tests/quant/research/test_matrix.py tests/quant/analytics/test_metrics.py -q`

预期：全部通过。

- [x] **步骤 5：提交**

运行：`git add core/quant/research/matrix.py tests/quant/research/test_matrix.py && git commit -m "feat: 增加全量信号事件研究模式"`

### 任务 3：全量运行与结果校验

**文件：**
- 创建：`research/backtests/2026-08-30-full-signal-event-study/**`
- 修改：`.planning/full_signal_event_study_20260830/findings.md`
- 修改：`.planning/full_signal_event_study_20260830/progress.md`

- [ ] **步骤 1：运行相关测试与全量后端测试**

运行：`.venv/Scripts/python.exe -m pytest -q`

预期：全部通过。

- [ ] **步骤 2：执行最近十年事件研究**

运行：`.venv/Scripts/python.exe -m core.quant.research.matrix --mode event --output research/backtests/2026-08-30-full-signal-event-study --start 2016-08-29 --end 2026-08-27`

预期：11 组策略全部生成报告、逐事件明细和比较表。

- [ ] **步骤 3：校验结果**

确认每组 `buy_event_count <= signal_count`、`closed_event_count <= buy_event_count`、胜率位于 0 到 1、组合净值未用于事件排序，并抽查同一股票事件时间不重叠。

- [ ] **步骤 4：记录分析结论**

将胜率、置信下限、平均/中位收益、盈亏因子、样本量、退出原因和异常样本写入研究 README 与规划发现文件。

- [ ] **步骤 5：提交并推送**

运行：`git add core tests docs research/backtests/2026-08-30-full-signal-event-study && git commit -m "research: 完成全量信号事件研究" && git push origin main`
