# AI 个股深度研报 Agent — 任务规划

> 创建日期：2026-06-29 | 状态：规划中

## 目标

在个股分析页面新增 AI 深度研报功能。用户搜索股票后，点击"AI 分析"按钮，后端并行调用 3 个 Agent 分析，生成结构化研报呈现在 K 线图下方。

## 架构决策

| 决策 | 选择 | 理由 |
|------|------|------|
| Agent 框架 | 无框架，asyncio + llm_client.py | 项目已有 LLM 客户端，不需要 LangChain 等重型依赖 |
| 新闻搜索 | AkShare `stock_news_em()` + 情绪分析 | 按代码搜新闻，LLM 直接做情绪判断 |
| 数据传递 | 子 Agent 输出 JSON，压缩后喂综合 Agent | 借鉴 DojoAgents Context Compressor |
| 输出格式 | 结构化 JSON → 前端渲染为卡片 | 技术/新闻/基本面/风险/评级 5 个区块 |
| 事件日历 | AkShare 分红/财报数据 | 补充 DojoAgents 的 event_remind 能力 |

## 阶段

### 阶段 1：新闻搜索 + 情绪分析
- [ ] 创建 `core/stock_news.py`：按代码搜索新闻
- [ ] LLM 情绪分析 Prompt
- [ ] API 端点 `GET /api/stock/news/{code}`

### 阶段 2：技术面 Agent
- [ ] 创建 `core/agents/technical.py`：K线数据 → Prompt → LLM分析
- [ ] 结构化输出：趋势/支撑压力/信号

### 阶段 3：基本面 Agent
- [ ] 创建 `core/agents/fundamental.py`：PE/PB/ROE → Prompt → LLM分析
- [ ] 结构化输出：估值评价/行业对比

### 阶段 4：综合研判 + 前端
- [ ] 创建 `core/agents/synthesis.py`：汇总三个 Agent → 最终评级
- [ ] API 端点 `GET /api/research/{code}`
- [ ] 前端 Research 页面集成

### 阶段 5：事件日历
- [ ] 分红日、财报日、股东大会数据
- [ ] 整合到研报的风险提示区块

## 技术栈

- Python asyncio（并行 Agent 调用）
- `llm_client.py`（已有，DeepSeek）
- AkShare（新闻 + 事件数据）
- SSE（流式返回分析进度）

## 遇到的错误

| 错误 | 解决方案 |
|------|---------|
| - | - |
