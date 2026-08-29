# AI 个股分析 — 研究发现

## DojoAgents 架构分析

### 核心设计（值得借鉴）

1. **Context Compressor** — 上下文过长时自动压缩成摘要，加 `[CONTEXT COMPACTION — REFERENCE ONLY]` 前缀防止 Agent 被旧信息误导
2. **Temporal Context** — 每次 Agent 调用前注入当前精确时间+时区，防止 LLM 用过期数据
3. **Think Scrubber** — 流式输出时自动过滤 `think/reasoning` 内部推理标签
4. **Tool Budget** — 限制每个 Agent 能调多少次工具，防止循环

### 数据源对比

| DojoAgents 有 / 我们缺 | 优先级 | AkShare 替代 |
|------------------------|--------|-------------|
| 个股关联新闻（stock_news） | ✅ 高 | `ak.stock_news_em()` |
| 事件日历（event_remind） | ✅ 高 | `ak.stock_dividents_em()` 等 |
| 外汇K线（forex_kline） | ❌ 不需要 | - |
| 市场动态预计算 | ⚠️ 次要 | - |

### 我们不需要照搬的

- Agent Loop 引擎 — 太复杂，我们用 asyncio.gather 即可
- Harness 状态管理 — 我们的 Agent 不调外部工具
- 多市场数据 — 我们专注 A 股

### 业界验证

- TradingAgents-CN（23K stars）：相同的三 Agent 模式已验证
- 开源证券报告：多模型情绪等权合成，年化 11.17%
- 中信建投：Qwen-Max + DeepSeek-Chat 融合分析，超额 1.08%

## 数据源调查

### AkShare 可用接口

- `ak.stock_news_em(stock="600519")` — 个股新闻
- `ak.stock_dividents_em()` — 分红日历
- 已有：`/api/stock/fundamentals`、K线数据、LLM 客户端
