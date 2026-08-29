# 项目阅读发现

## 仓库概览

- 定位：个人 A 股 AI 投资分析系统，只提供研究与认知支持，明确禁止自动下单。
- 技术栈：Python 3.13、FastAPI、Pydantic 2、React 18、Vite 5、pandas、SQLite、DeepSeek。
- 数据边界：飞书保存云端记录，Git 保存代码，本地 `data/` 保存可再生行情和研报数据库。
- 主目录：`api/` 薄 API，`core/` 业务与分析引擎，`agents/` 提示词，`web/` React SPA，`tests/` 测试，`scripts/` 建库与同步。
- 当前分支 `main`，HEAD 为 `d5c0ebb fix: restore portfolio attribution`。
- 工作树有大量用户未提交修改和新增文件；本次只读，不触碰这些业务改动。
- 仓库没有 `AGENTS.md`、`GEMINI.md` 或 `CLAUDE.md`；README 指定优先阅读 `docs/AI_CONTEXT.md`。

## 初步功能面

- 个股研究：统一快照、质量门槛、Z 哥指标、四路分析、综合决策与研究报告。
- 组合与复盘：持仓、判断记录、校准、回顾。
- 选股与情报：Z 哥筛选、新闻/宏观情报。
- 前端页面：Dashboard、Screen、Research、Portfolio、News、Record、Review、Calibration。

## 核心架构与链路

- FastAPI 在 `api/main.py` 组装 `ResearchStore`、`ProjectDataProvider`、`ResearchService`、`IntelligenceStore` 和 `IntelligenceService`；API 层主要负责校验、HTTP 转接和后台任务。
- AI 个股研究通过 `POST /api/research/ai/{code}/start` 入队，FastAPI `BackgroundTasks` 异步执行；前端再轮询 job 接口并读取 current report。
- 研究流水线：构建不可变快照 → 并行补新闻/事件/宏观 → 严格质量门槛 → 后端计算 Z 哥信号 → 四路分析器 → 综合决策与 Pydantic 校验 → SQLite 持久化。
- 阻断规则：三个周期全被质量门槛阻断，或技术/基本面关键分析失败，或至少两路分析失败时，不生成明确建议。
- 报告生命周期：短/中/长有效期分别 1/7/30 天，并在读取当前报告时检查价格、财报等失效条件。
- 前端不是路由库，而是 `App.jsx` 用本地 `activePage` 状态切换八个页面；统一由 Sidebar 导航，ErrorBoundary 隔离页面错误。
- 前端存在两种请求封装：`apiFetch` 吞掉错误并返回 null，`apiRequest` 抛出错误供新页面显式处理。
- `docs/AI_CONTEXT.md` 是当前架构契约；`docs/ACCEPTANCE.md` 仍包含早期 Streamlit / 飞书验收表述，部分内容已落后于当前 React + FastAPI 架构。

## 开发约束

- 密钥只允许出现在本机 `.env`；LLM 默认 DeepSeek OpenAI-compatible API。
- 事实要求来源和时间；LLM 输出必须经过严格 Pydantic 校验。
- 完成开发应跑后端全量测试、前端测试与构建。

## 业务模块细节

- 四路分析器为 technical、fundamental、industry_macro、news_event，使用 `asyncio.gather` 并行调用 LLM；每一路只拿与自己维度相关的快照片段，返回严格 `AnalyzerResult`。
- 综合决策为短/中/长三周期设置不同权重：短期偏技术与新闻，长期偏基本面、估值和宏观；结果再过确定性的质量阻断、致命风险和最大仓位规则。
- 风险偏好最大仓位上限为保守 15%、均衡 25%、激进 35%；致命风险词会清空所有交易计划并把报告标记为 blocked。
- 事实快照并发加载身份、K 线、财务历史和持仓，保留来源戳与冲突；质量门槛校验身份、最新价、至少 120 根 K 线、K 线完整性、财务时效和来源有效性。
- 信息情报是另一条独立链路：宏观结构化事实 + 自选股 7 日滚动新闻 → 内容哈希增量判断 → LLM 分析 → SQLite 版本化保存；失败时优先保留上一版有效判断。
- 数据层主要依赖本地 `data/market_data.sqlite`，同时通过 AkShare、pytdx/Baostock 等补行情、财务、新闻和宏观数据。
- 选股引擎提供 B1、红砖、B1 宽松、周线 B1、B2、Tepu、单针七套规则，详情计算和前端卡片/弹窗分离。

## 技术债与观察

- `api/main.py` 约 38 KB，兼有市场、新闻、判断、研究、选股、持仓、同步等大量端点，虽称薄层但文件已经偏大。
- `core/data_fetcher.py` 约 24 KB，存在两个同名 `get_price()`，后一个用 `# noqa: F811` 明确覆盖前一个，可读性和维护风险较高。
- `web/src/pages/Portfolio.jsx` 约 29 KB、Dashboard 约 16 KB，页面组件体积偏大。
- Dashboard 仍保留 MOCK_INDICES/MOCK_SECTORS 作为兜底或静态板块展示。
- `FeishuClient` 分页仍有 TODO(P1)，可能导致记录较多时读取不完整。
- 早期模块和新模块的错误语义不统一：部分接口/前端请求静默兜底，严格研究链路则显式 blocked/failed。

## 当前验证状态（2026-08-20）

- 后端：`pytest -q` 结果为 409 passed、7 skipped、3 failed（共 419 项）。
- 前端：Vitest 6 个文件、11 项测试全部通过。
- 前端生产构建成功，但主 JS chunk 为 608.47 kB，Vite 给出超过 500 kB 的代码分割警告。
- 后端同时产生约 5,882 条 warning，绝大多数来自 pandas 对 bool 按位取反的弃用警告；FastAPI `@app.on_event('startup')` 也已弃用。
- 失败 1：K 线来源测试把数据写成“当月 1-5 日”，实现按“今天往前 days+10 天”查询；在 8 月 20 日运行时大部分测试数据落在窗口外，返回 `no_upstream`。这是日期相关的测试夹具问题。
- 失败 2/3：研究服务测试的固定快照时间为 2026-08-05，而服务补充外部事实后把 `captured_at` 更新到当前 2026-08-20；原有来源戳变旧，质量门槛提前阻断，导致原本要覆盖后续阶段的测试无法到达分析器/完成阶段。单独对原始固定快照做质量检查仍为 100 分通过，说明失败由服务内时间推进触发。
- 工作树当前共有 57 个状态条目：21 个已跟踪文件修改、36 个未跟踪条目，明显处于进行中的开发状态。
- 本地数据库约 367.6 MB，最近运行测试/API 导入时仍有写入或初始化行为。
- SQLite 有 24 张表；FastAPI 应用有 51 条总路由，其中 46 个唯一 `/api` 路径。
- 本机配置检查显示飞书与 LLM 均 ready，模型为 `deepseek-v4-flash`；未读取或输出密钥值。
- 开发依赖使用的是 `httpx2` 2.9.1 而不是常见的 `httpx`，项目内没有直接导入二者；若后续引入 FastAPI `TestClient`，需要复核兼容性和依赖意图。

## 建议阅读顺序

1. `README.md` 与 `docs/AI_CONTEXT.md`：定位、红线和当前契约。
2. `web/src/App.jsx`、`api/main.py`：页面面貌和 API 能力全景。
3. `core/research_service.py`：个股研究主流程。
4. `core/research_snapshot.py`、`research_analyzers.py`、`research_decision.py`：事实、AI 分析和确定性护栏。
5. `core/zg_indicators.py`、`zg_screen.py`、`research_zg.py`：Z 哥指标与筛选。
6. `core/intelligence_service.py`：宏观和新闻情报增量链路。
7. `tests/`：实际接口契约与边界条件。

## 检查错误补充

- 首次用 PowerShell 拼接 `python -c` 查询 SQLite 表名时引号转义造成 SyntaxError；下一次改用 PowerShell here-string 传代码。

## 检查错误

- PowerShell 下 `rg core/*.py` 因 Windows glob 解析失败；后续改用 `rg ... core -g '*.py'`，不重复原命令。
