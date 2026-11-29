# 通用策略平台实现计划

目标：在同一工程中以注册插件运行策略，统一版本、信号快照、回测和单股比较；保留冻结研究代码。
架构：core/strategy_platform 是应用适配层，core/quant 是只读依赖。API 接收注册 ID 而非文件路径；任务独立进程串行执行，报告写独立目录。
技术栈：已有 Python/Pydantic/Pandas/DuckDB/FastAPI/React/Vite，无新依赖。
用户要求当前会话直接开发，不使用子代理，不另建前端。

- [x] 注册表与不可变版本：tests/strategy_platform/test_registry.py 先覆盖内置策略、固定 hash、实验派生、未知因子、无退出/仓位/乐观成交拒绝。复用现有 StrategySpec 并实现 registry.py，运行 `.venv/Scripts/python.exe -m pytest tests/strategy_platform/test_registry.py -q`。
- [x] 数据与插件：tests/strategy_platform/test_plugins.py 先覆盖当日截断、eligibility、稳定排序、next-open、D23 排名适配与市场阻断。实现 plugins.py、data.py、reporting.py；已有执行器不改。策略一复用 D56 修复函数与冻结 providers。
- [x] 作业与 HTTP：tests/strategy_platform/test_service.py、test_api.py 覆盖任务文件、拒绝越权参数、失败/中断、并发提交单队列、只读 paper。实现 service.py、worker.py、api/strategy_platform.py，挂载 main；运行相关 pytest。
- [x] 前端：先写真实选股/研究/比较的交互测试，移除相应页面的示例数据。创建 platformApi.js、平台共享组件，接入三个既有页面；展示冻结/实验、数据日期、真实阶段、失败原因；保留旧 API 与原 Screen。
- [x] 回归：`.venv/Scripts/python.exe -m pytest tests -q --disable-warnings`；`npm.cmd test`、`npm.cmd run build`（web）；真实库只读目录/状态/单日筛选冒烟；冻结哈希校验；更新 AI_CONTEXT 与交接文档。不自动提交用户其他改动。
