# 每日波段候选精研运行手册

## 固定入口

工作目录为项目根目录。所有命令使用 `.venv\Scripts\python.exe`。网页入口为侧栏“每日推荐”，`/?picks=today` 与 `/?picks=history`；网页只读本地账本，不调用模型。

先检查香港时间日期及官方交易日历；非交易日结束。研究用现有 Tushare 数据同步/策略初筛，最多初筛 10 个、精研 5 个、推荐 0–3 个，5–20 交易日波段，主板和股票类 ETF。新闻与基本面必须实际查询且保留来源。技术、财务、新闻缓存按哈希复用；不重读全量飞书记录和回测目录，不每日重开发同步/选股程序。没有已验证可用的筛选入口或数据不齐则发表 blocked 空报告，注明缺口。

## 页面数据发布

每次生成 `output/daily-picks/YYYY-MM-DD/candidates.json`，其 JSON 结构必须是完整日报对象，而非候选数组。已有同日研究不覆盖，修改另存 `candidates-v2.json`。不要手工写数据库或篡改已发布快照。

```powershell
.\.venv\Scripts\python.exe -m core.daily_picks.cli schema
.\.venv\Scripts\python.exe -m core.daily_picks.cli publish output/daily-picks/YYYY-MM-DD/candidates.json
.\.venv\Scripts\python.exe -m core.daily_picks.cli refresh
```

发布命令输出真实 `published_at` 与 id；**只有发布命令成功才算已推送到页面**。验证网页 API `/api/daily-picks/latest` 的 id 一致。价格/曲线刷新失败时推荐仍留档，报告需说明跟踪状态，不能声称曲线完整。每个交易日无论是否有新候选都执行 refresh，持续更新历史全部推荐。

合法报告示例（空批次；日期和时间必须替换为当前真实研究时点）：

```json
{
  "schema_version": 1,
  "report_date": "2026-11-16",
  "market_as_of": "2026-11-16",
  "generated_at": "2026-11-16T20:40:00+08:00",
  "status": "complete",
  "market_summary": "本交易日市场状态与选股结果的事实摘要",
  "limitations": [],
  "candidates": []
}
```

有候选时，每项必须包含：`ts_code`（含 .SH/.SZ）、`name`、`asset_type`（stock/etf）、`strategy`、`reference_date`（与 market_as_of 相同）、`reference_close`（未复权收盘价）、`thesis`、`technical`、`fundamentals`、`news_summary`、`entry_condition`、`invalidation`、`exit_condition`、`risks`（非空字符串数组）、`sources`（非空数组，每项 title、url，可加 published_date）。可选 industry、reference_adj_factor。仅接受境内主板/ETF 代码，证券类型与股票类属性仍需研究者核查基金资料，不能凭代码前缀断言类型。

status 为 blocked 时 candidates 必须为空、limitations 必须非空。真实生成时间不得晚于实际发布，禁止追溯生成旧推荐或用回测样本伪造历史。相同完整对象重复发布幂等，内容更改追加新版本并显示原版。

## 观察口径

- 推荐收盘参考价归零的曲线；另列实际发布后紧接交易日开盘价归零的曲线。后者只是价格观察，涨停、停牌和条件未触发都不代表可成交。
- 使用同一 Tushare 因子口径：`close_t × factor_t / (base_price × factor_base) - 1`。参考价格保留发布原值，因子从行情缓存读取。缺因子留空，不偷换未复权价格；缺下一交易日开盘不顺延。
- 5/10/20 日指标按实际发布日之后的交易日历计数；停牌缺报价显示空白。最大回撤包括基准点；不含费用、滑点，也不是实际账户收益或分红再投资总收益。
- 历史价格由 Tushare `daily`/`adj_factor`、ETF `fund_daily`/`fund_adj` 获取；代码引用接口文档：[ETF 日线](https://tushare.pro/document/2?doc_id=127)、[ETF 复权因子](https://tushare.pro/document/2?doc_id=199)。接口权限不足时标记失败，不切换来源凑曲线。
- 网页参考价、实际发布日与行情日分别可见，不能将过期参考价视作发布时可成交价。

## 存储与检查

`data/daily_picks.sqlite` 为独立追加推荐账本和行情缓存；定时研究原文在 output/daily-picks。`python -m core.daily_picks.cli status` 查看最新发布日期和跟踪状态。空页面表示尚未正式发布真实推荐，不能填测试股票装作已经上线推荐。

## 推荐页面使用与内容顺序（2026-11-15）

候选以摘要卡呈现，点击股票名称或“看 K 线”打开既有 K 线、量能、完整 K/D/J、MACD 和砖型图组件。详细研究和后续价格表现分别放在详情页签；历史记录支持名称/代码、日期和资产类型检索，修订收在版本记录。URL 保存所选推荐和视图，刷新不会丢失定位。

为保证摘要可读，thesis 首句直接说明主要入选理由，entry_condition 首句说明最关键的参与前提，risks 数组第一项写最重要且有证据的风险。摘要展示这三项，完整研究和全部来源仍保留在详情中；不要为界面伪造评分、胜率、条件触发或持仓状态。

图表当前使用明确标注的未复权完整 OHLCV，不与复权价格观察曲线混用；显示当前行情及日期，并非推荐发布时截图。它独立读取/缓存所需行情，不调用模型，不改变推荐内容或真实持仓。
