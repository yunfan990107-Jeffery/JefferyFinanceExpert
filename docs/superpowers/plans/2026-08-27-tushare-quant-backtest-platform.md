# Tushare 量化回测平台实现计划

> **面向 AI 代理的工作者：** 按 `docs/superpowers/tasks/quant/README.md` 分配工作。单 AI 可使用 superpowers:executing-plans；多 AI 并行时每个代理只执行一张任务卡。步骤使用复选框（`- [ ]`）跟踪进度。

**目标：** 在现有 JefferyFinanceExpert 仓库中建设基于 Tushare 2000 的可复现 A 股日线量化回测内核，并支持 B1、砖型图、双上五组合与单股策略寻优。

**架构：** 新增 `core/quant/`，按数据、因子、策略、撮合和分析分区；共享不可变契约先冻结，五个实现工作包随后并行。Tushare 原始数据进入独立 DuckDB，策略由受限 JSON 组合，t 日收盘信号默认在 t+1 开盘撮合。

**技术栈：** Python 3.13、pandas、Pydantic 2、DuckDB、Tushare Pro SDK、FastAPI、pytest。

---

## 1. 执行拓扑

```text
Q0 契约基线（必须先合并）
        │
        ├── Q1 数据平台 ──────┐
        ├── Q2 因子平台 ──────┤
        ├── Q3 策略平台 ──────┼── Q6 应用集成 ── Q7 仓库集成与验收
        ├── Q4 撮合引擎 ──────┤
        └── Q5 分析寻优 ──────┘
```

第一波只有 Q0。Q0 合并后，Q1-Q5 可以五路并行。Q6、Q7 由一个集成负责人串行完成。

## 2. 共同执行规则

- 每个 AI 先阅读：
  - `docs/AI_CONTEXT.md`
  - `docs/superpowers/specs/2026-08-27-tushare-quant-backtest-platform-design.md`
  - 自己被分配的任务卡
- 开始前运行 `git status --short`，不得清理、覆盖或提交已有用户修改。
- 并行工作包只修改任务卡列出的文件；禁止 `git add .`。
- Q1-Q5 不修改 `requirements.txt`、`.gitignore`、`api/main.py`、`docs/AI_CONTEXT.md` 或 `core/quant/contracts.py`。
- 每个工作包使用自己的临时 DuckDB 和临时目录。
- 测试必须先失败、再实现、再通过；提交前运行任务卡中的完整测试。
- 任何契约变更先停止编码，向集成负责人提交具体差异，不得私自修改共享类型。
- 不写自动下单、券商接口、分钟回测或 LLM 运行依赖。
- 不在源码、测试、文档、命令输出或 commit 中放置 Tushare Token。

## 3. 分支与工作区

推荐分支：

| 工作包 | 分支 |
|---|---|
| Q0 | `codex/quant-contracts` |
| Q1 | `codex/quant-data` |
| Q2 | `codex/quant-factors` |
| Q3 | `codex/quant-strategy` |
| Q4 | `codex/quant-engine` |
| Q5 | `codex/quant-analytics` |
| Q6 | `codex/quant-integration` |
| Q7 | `codex/quant-finalize` |

如果多个 AI 共享同一个物理工作区，则禁止它们切换分支或同时提交；让它们只编辑各自独占目录，最终由集成负责人分路径提交。更安全的方式是：Q0 合并后，从同一 Q0 commit 为 Q1-Q5 创建独立 worktree。

当前主工作区包含大量用户未提交修改。Q1-Q5 都以新目录为主，不能为了获得“干净状态”执行 reset、checkout、stash 或删除文件。

## 4. 文件所有权

| 文件范围 | 唯一负责人 |
|---|---|
| `core/quant/contracts.py`, `core/quant/errors.py`, `tests/quant/test_contracts.py` | Q0 |
| `core/quant/data/**`, `scripts/quant_sync.py`, `tests/quant/data/**` | Q1 |
| `core/quant/factors/**`, `tests/quant/factors/**` | Q2 |
| `core/quant/strategy/**`, `config/quant/**`, `tests/quant/strategy/**` | Q3 |
| `core/quant/engine/**`, `tests/quant/engine/**` | Q4 |
| `core/quant/analytics/**`, `tests/quant/analytics/**` | Q5 |
| `core/quant/config.py`, `core/quant/service.py`, `core/quant/cli.py`, `api/quant.py`, `tests/quant/integration/**` | Q6 |
| `requirements*.txt`, `.gitignore`, `api/main.py`, `docs/AI_CONTEXT.md`, 全量验收 | Q7 |

`core/quant/__init__.py` 由 Q0 创建。Q1-Q5 只创建各自子包的 `__init__.py`。

## 5. 工作包总览

### Q0：契约基线

**任务卡：** `docs/superpowers/tasks/quant/Q0-contracts.md`

交付不可变事件、标准列、枚举、协议和共享测试夹具。完成后必须先合并，Q1-Q5 才能基于同一 commit 开始。

### Q1：Tushare 数据平台

**任务卡：** `docs/superpowers/tasks/quant/Q1-data-platform.md`

交付 Provider、DuckDB Schema、Repository、同步、质量检查、复权和股票池。不得实现因子或回测。

### Q2：版本化因子平台

**任务卡：** `docs/superpowers/tasks/quant/Q2-factor-platform.md`

交付公共因子、B1、砖型图、双上五、评分和注册中心。输入仅为标准 DataFrame，不访问数据库。

### Q3：策略规格平台

**任务卡：** `docs/superpowers/tasks/quant/Q3-strategy-platform.md`

交付 Pydantic 策略模型、规范化哈希、受限条件树、排序和初始策略 JSON。不得实现账户和成交。

### Q4：A 股撮合引擎

**任务卡：** `docs/superpowers/tasks/quant/Q4-engine-platform.md`

交付费用、T+1、整手、停牌、涨跌停、订单、持仓和内存回测循环。不得连接 Tushare 或 DuckDB。

### Q5：评估与单股寻优

**任务卡：** `docs/superpowers/tasks/quant/Q5-analytics-platform.md`

交付指标、报告、实验身份、walk-forward 和参数寻优。通过可调用 runner 接口运行，不依赖具体引擎实现。

### Q6：应用集成

**任务卡：** `docs/superpowers/tasks/quant/Q6-app-integration.md`

在 Q1-Q5 合并后连接数据、因子、策略、引擎和分析，提供 CLI、独立 Router 和端到端测试；不修改 `api/main.py`。

### Q7：仓库集成与验收

**任务卡：** `docs/superpowers/tasks/quant/Q7-final-integration.md`

单点修改共享依赖、gitignore、主 API 路由和 AI 交接文档，运行全量回归、性能基准和真实小范围 smoke test。

## 6. 合并门槛

每个并行工作包合并前必须提供：

```text
工作包：Qn
分支/commit：<hash>
修改文件：<精确列表>
测试命令：<实际执行命令>
测试结果：<通过数量和耗时>
契约变化：无 / <明确变更提案>
已知限制：<只列真实限制>
```

集成负责人逐包检查：

```powershell
git diff --check <base>..<branch>
git diff --name-only <base>..<branch>
pytest <该工作包测试目录> -q
```

任何工作包修改了不归属自己的文件，都先拆分或退回，不带冲突强行合并。

## 7. 最终验收命令

```powershell
pytest tests/quant -q
pytest -q
python -m core.quant.cli data init --db data/quant/quant.duckdb
python -m core.quant.cli data audit --db data/quant/quant.duckdb
python -m core.quant.cli backtest run --strategy config/quant/strategies/zg_combo_v1.json
git diff --check
```

真实 Tushare smoke test 仅在本机存在 `TUSHARE_TOKEN` 时显式执行，测试窗口限制为 5 个交易日，不在默认 pytest 中访问网络。

## 8. 完成定义

- Q0-Q7 均满足各自任务卡验收条件。
- 相同数据版本和策略哈希重复运行得到一致交易流水和指标。
- B1、砖型图、双上五通过黄金样本与截断不变性测试。
- A 股 T+1、整手、费用、停牌和涨跌停测试通过。
- 单股寻优包含训练、验证和测试分段以及最小交易次数门槛。
- 报告显示幸存者偏差、历史 ST 近似、日线成交模型和费用参数。
- 没有改变现有选股页面、持仓、K 线和 AI 研报行为。
