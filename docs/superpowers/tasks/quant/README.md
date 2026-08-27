# Tushare 量化回测平台并行任务索引

## 推荐调度

1. 先分配 `Q0-contracts.md` 给一个 AI。
2. Q0 完成、测试通过并合并后，同时分配 Q1-Q5 给五个 AI。
3. Q1-Q5 全部合并后，分配 Q6 给集成 AI。
4. 最后分配 Q7 给同一个集成 AI 完成共享文件修改和验收。

如果只有三个 AI：

- AI 1：Q0 → Q1。
- AI 2：Q2 → Q3。
- AI 3：Q4 → Q5。
- 三者完成后由 AI 1 或主 AI 完成 Q6-Q7。

如果有五个及以上 AI，不建议继续细拆 Q1-Q5；继续拆分会增加共享文件和契约沟通成本。

## 任务卡

- `Q0-contracts.md`：共享契约，串行前置。
- `Q1-data-platform.md`：Tushare、DuckDB、数据质量。
- `Q2-factor-platform.md`：B1、砖型图、双上五及评分。
- `Q3-strategy-platform.md`：JSON 策略和条件树。
- `Q4-engine-platform.md`：A 股撮合与账户。
- `Q5-analytics-platform.md`：指标、报告和单股寻优。
- `Q6-app-integration.md`：CLI、API 和端到端连接。
- `Q7-final-integration.md`：依赖、主路由、全量验收和交接。

每张任务卡都可以直接复制给一个 AI。任务卡的业务基线以设计规格为准，不能根据旧 `zg_screen.py` 自行恢复已经删除的条件。

