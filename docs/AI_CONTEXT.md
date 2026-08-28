# AI Agent 项目上下文

> 新 AI 第一读此文件。PrivateFinanceExpert 是个人 A 股研究与复盘系统，只提供研究支持，不自动下单。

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
- K 线复用现有实现；黄白线和砖型数据只接受 `/api/zg/{code}` 的后端权威序列，前端不重算。
- AI 研报固定含短、中、长期三个周期，一句话建议、具体买卖点与依据、价格区间、触发条件、分批仓位、基本面概览和外部新闻影响。
- 技术面、基本面任一路失败，任意两路分析失败，或严格质量门槛阻断时，不输出明确买卖点。
- 报告有短期 1 日、中期 7 日、长期 30 日有效期；新财报、重大事件、价格失效规则或 Z 哥趋势反转可令报告失效。

## API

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
