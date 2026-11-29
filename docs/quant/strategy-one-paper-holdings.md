# 策略一模拟持仓：运行说明

工作台首页和「量化交易系统」侧栏均有入口。新账本从 ¥100,000 空仓开始，旧百万账户、策略研究历史、真实持仓互不相通。唯一策略为冻结 D23，使用原买入及仓位规则、7% 成本止损、20 个有报价交易日上限、ST 保护，单边滑点 20bp。保留原前瞻协议的 25% 账户回撤保护：触发后停止开仓，允许退出。日线开盘撮合是模拟，不保证有实际盘口成交。

每天北京时间 18:30，Windows 任务 `JefferyFinanceExpert-PaperHoldings` 拉取交易日历及所需 Tushare 数据（首次会补历史行情、财务公告等）；休市跳过。完整数据到达后，按当日开盘模型结算上一交易日的指令，当日收盘估值并生成下一交易日指令。只有次日开盘前落盘的信号可入账；错过确认窗口则暂停，不能把事后重算变成前瞻交易。失败有间隔重试，定时与人工运行互斥，成功后重复运行不重复记账。页面 30 秒刷新读取，不执行任务。

Windows 任务使用当前用户登录会话；浏览器、API、Codex 无需保持开启。电脑须开机并处于可运行状态、当前用户仍登录且网络可用。账户不使用大模型和券商接口。

- 查看任务：`Get-ScheduledTaskInfo -TaskName JefferyFinanceExpert-PaperHoldings`。
- 手动运行同一任务：`Start-ScheduledTask -TaskName JefferyFinanceExpert-PaperHoldings`（不会绕过交易日及时间限制）。
- 暂停任务：`Disable-ScheduledTask -TaskName JefferyFinanceExpert-PaperHoldings`。这只停止定时触发，不删除账本；错过期限需明确处理，重新启用不会补造交易。
- 初始化或重新注册：`powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/enable_paper_holdings.ps1`。
- 日志：`logs/paper-holdings.log`；账本：`data/quant/paper/strategy-one-d23-100k/`；只读 API：`GET /api/strategy-platform/paper-holdings`。

每个结算日保存输入校验、持仓、订单、成交及净值。历史记录不可覆盖；输入变更或冻结代码变更会拒绝写入。请保留账本目录及其 `inputs/`，避免冻结时引用的行情快照丢失。

「每日操作日志」在账户概览下方，默认跟随最近结算，可按日期查看。它区分开盘实际模拟成交、收盘筛选结果及下一交易日指令。空仓、未放行及未成交的日期同样显示；历史快照缺失或校验失败时，仅展示可核验的账本内容，不把缺失数据解释成没有信号。接口为 `GET /api/strategy-platform/paper-holdings/log/{YYYY-MM-DD}`，不触发交易或改写账本。
