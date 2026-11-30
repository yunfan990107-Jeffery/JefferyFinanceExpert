# AI Agent 项目上下文

> 本文记录模块上下文。开发与回测的文件落点、各账本的读写入口和可复用实现，先查[项目架构与保存规范](项目架构与保存规范.md)。PrivateFinanceExpert 是个人投资研究与复盘系统，只提供研究支持，不自动下单。

## 每日推荐与历史追踪（2026-11-15）

- [运行手册](daily-picks-runbook.md)：每日 20:30 精研任务通过 `core.daily_picks.cli publish` 正式发布，再用 `refresh` 增量更新历史行情。页面入口 `/?picks=today` / `/?picks=history`，只读 `/api/daily-picks`，独立 `data/daily_picks.sqlite`；无正式发布时保持真实空态。勿把回测或测试数据导入真实推荐历史。
- 首先读简短手册与必要策略索引，后续按哈希只读变化，不重复加载飞书全量聊天。历史双曲线是复权价格观察，不表示条件触发或实际成交；原始研究追加保存，修订不覆盖。
- 2026-11-15 UX 更新：候选摘要→K线/研究/表现三视图，`/api/daily-picks/records` 跨历史检索并收拢版本；推荐 chart 接口复用 KlineChart/BrickChart，完整 K/D/J、量能和黄白线。图表明确使用未复权当前行情，观察曲线仍是复权口径。手机带文字底部导航。Dashboard 改读 `/api/dashboard/*` 只读缓存，不再在普通浏览中调用 `/api/news` 模型/外部入库链路；显示实际行情日期与过期提醒。

## 策略研究接手必读（2026-10-21）

- [策略二：砖型图](quant/strategies/strategy-02-brick/README.md)：2026-10-23首轮13项研究收束，未过独立买入优势门槛，不进入账户优化；[最终决策报告](../research/backtests/2026-10-22-strategy-two-brick/DECISION-2026-10-23.md)包含全矩阵、对照和案例。不是正式交易规则；策略一冻结，不继承旧缓存股票池或把重复历史当新OOS。
- [砖型图隔夜/量价补充](../research/backtests/2026-10-22-strategy-two-brick/overnight-2026-10-23/README.md)：2026-10-24完成，用户授权取消黄线后固定4量价组×2时点，8项平均净收益均为负。理论同收盘入场仍有前视/成交风险，H1伴随对照也未通过；不覆盖首轮证据，不改生产选股。
- [研究资产目录与复用说明](quant/research-assets-guide.md)：`core/research_assets`提供356个缓存文件的内容索引和受限投影，实际目录在`data/research_assets/catalog.md`。没有认证通用全市场特征库；D6混合面板禁止作特征，D42/D54为受限样本，原文件与冻结依赖未迁移。
- [策略一研究经验手册](quant/strategy-research-experience-handbook.md)：原始战法至 D56 的推演、失败与纠错；旧绩效必须服从最终修复口径，历史反复使用不等于新样本外。
- [新策略研究模板](quant/strategy-research-template.md)：开题、数据时点、对照、实验预算、停止条件与交付清单。策略一维持两个冻结候选作模拟验证，不自动升级实盘或重开无边界调参。
- [策略一文件保留与清理审计](quant/strategy-one-file-retention-audit-2026-10-21.md)及[清理完成/恢复记录](quant/strategy-one-cleanup-completed-2026-10-21.md)：已执行前两批，旧大平台任务与临时副本在项目旁恢复目录；冻结证据、活跃输入、大缓存及旧研究未动，不能清空全部缓存或旧研究。

## 当前架构

```text
web/src/                         Vite + React 18 模块化 SPA
  pages/Research.jsx             个股 K 线 / AI 研报响应式分屏
  components/KlineChart.jsx      Lightweight Charts K 线
  components/research/           黄白线、砖型图、三周期研报与买卖计划
api/main.py                      FastAPI 薄接口、后台任务和状态查询
api/quant.py                     量化回测独立 Router（挂载于 main）
core/research_snapshot.py        不可变事实快照、来源冲突和严格质量门槛
core/research_zg.py              权威 Z 哥图表序列与结构化信号
core/research_analyzers.py       四路并行专业分析器
core/research_decision.py        动态权重、价格/仓位规则与风险否决
core/research_service.py         快照 → 门槛 → 指标 → 分析 → 决策 → 持久化
core/research_store.py           SQLite 任务、版本、有效期和失效生命周期
core/quant/                      量化回测平台（data/factors/strategy/engine/analytics）
data/market_data.sqlite          本地行情、持仓、信号与研报（不入 Git）
data/quant/quant.duckdb          量化原始行情与实验仓库（不入 Git）
```

## 个股分析契约

- 页面仅分为 K 线图和 AI 研报两大部分；默认展示关键结果，详细研报按需展开。
- 个股的日、周、月线由 `/api/stock/kline/{code}` 使用统一日线生成，图表显示来源、截止日期、复权和最后一根的收盘状态。日线黄白线和砖型图使用 `/api/zg/{code}` 的序列。历史研究调用与数据口径见[项目架构与保存规范](项目架构与保存规范.md#已有实现从哪里找)。
- `GET /api/long-term` 读取本机投资账本。独立的刷新动作校验恒科估值或同步执行计划。正式策略配置在 [long_term_policy.json](../config/long_term_policy.json)，到账预算从私有数据库读取。
- AI 研报固定含短、中、长期三个周期，一句话建议、具体买卖点与依据、价格区间、触发条件、分批仓位、基本面概览和外部新闻影响。
- 技术面、基本面任一路失败，任意两路分析失败，或严格质量门槛阻断时，不输出明确买卖点。
- 报告有短期 1 日、中期 7 日、长期 30 日有效期；新财报、重大事件、价格失效规则或 Z 哥趋势反转可令报告失效。

## API

### 通用策略应用层（2026-10-20）

- `core/strategy_platform/`：版本目录、不可变实验、插件、后台进程与结果快照；包装复用 `core/quant`，不修改 D56 冻结量化代码。
- `api/strategy_platform.py` 挂载 `/api/strategy-platform`，仅接受注册策略 ID，不接受用户文件路径或 Python。
- 原量化三个页面已接真实目录/选股/回测/单股比较；旧研究工作台保留在 `LegacyQuantBacktest.jsx`，原 `Screen.jsx` 不变。
- 内置 D23、MA5/20 分批对照、声明式双上五模板。复杂策略走插件，简单策略走现有 StrategySpec。修改模板必须派生实验，冻结策略不能直接 JSON 改写。
- 原始 DuckDB 只读；运行产物在 `data/strategy_platform/`。每个任务独立进程，系统文件锁防止平台任务并发；与外部同步仍需避免 DuckDB 单写者冲突。
- 历史查询不是前瞻模拟。模拟账本只读展示状态，不会因刷新/回测而追加记录。完整说明与接手指南见 `docs/quant/strategy-platform-handoff.md`。

```text
POST /api/research/ai/{code}/start
GET  /api/research/ai/jobs/{job_id}
GET  /api/research/ai/{code}/current
GET  /api/research/ai/{code}/history
GET  /api/zg/{code}
POST /api/quant/backtests
GET  /api/quant/backtests/{run_id}
GET  /api/quant/backtests/{run_id}/report
POST /api/quant/optimizations/stocks/{ts_code}
GET  /api/quant/optimizations/{run_id}
GET  /api/quant/data/status
```

## 量化回测平台（Tushare）

- **数据源**：Tushare Pro 是唯一外部金融数据源（2000 积分账户）；Token 只从环境变量 `TUSHARE_TOKEN` 读取，绝不进入源码、日志、报告或 Git。回测链路不调用任何大模型，全部由确定性代码执行。
- **数据位置**：原始行情、同步批次、实验结果统一存 `data/quant/quant.duckdb`（单写者；同步写库时不要启动回测）；运行产物报告在 `data/quant/runs/`。开发测试一律用临时 DuckDB，不碰生产库。
- **CLI**：`python -m core.quant.cli data init|backfill|sync|audit`、`backtest run`、`optimize stock`、`experiment show`（stdout 输出 JSON，成功退出码 0、配置/质量错误 2、意外错误 1）。
- **必须展示的四项限制**：股票池为当前上市样本（幸存者偏差）；历史 ST 由 `namechange` 名称近似；日线保守 next-open 成交模型；费用参数为模拟值。
- **不包含**：自动下单、券商接口、分钟级数据、基于财报/新闻文本的因子。

## 本地启动与验证

```powershell
.\.venv\Scripts\python.exe -m uvicorn api.main:app --port 8000
Set-Location web
npm.cmd install --include=dev
npm.cmd run dev -- --port 3000
npm.cmd test
npm.cmd run build
```

LLM 默认配置：`LLM_BASE_URL=https://api.deepseek.com`、`LLM_MODEL=deepseek-v4-flash`、`LLM_THINKING=enabled`。真实 `LLM_API_KEY` 只能写入本机 `.env` 或进程环境，禁止写入源码、测试、文档或日志。

## 红线

- 不写自动下单或交易执行代码。
- 不提交 `.env`、密钥、个人数据或 `data/` 数据库。
- 研究事实必须有来源和时间；LLM 输出必须经过 Pydantic 严格校验。
- 大迭代使用 Superpowers；功能与修复遵循 TDD，完成前运行针对性测试、全量回归和前端构建。
- 保留用户已有未提交修改；禁止 reset、checkout 或覆盖无关文件。
