# Q7：仓库集成、真实校验与交接

> 最终串行任务。Q6 完成后由集成负责人执行。此卡是唯一允许修改共享依赖和 `api/main.py` 的工作包。

## 目标

把量化模块安全接入现有仓库，补齐依赖和忽略规则，运行全量回归、性能基准及 Tushare 小范围 smoke test，并更新其他 AI 的首读文档。

## 文件所有权

- 修改：`requirements.txt`
- 修改：`.gitignore`
- 修改：`api/main.py`
- 修改：`docs/AI_CONTEXT.md`
- 修改：`docs/ACCEPTANCE.md`
- 创建：`tests/quant/test_performance.py`
- 创建：`tests/quant/test_tushare_smoke.py`

除修复真实集成缺陷外，不修改 Q1-Q6 文件；修复必须由对应工作包负责人提交或单独记录原因。

## 精确变更

`requirements.txt` 在行情数据段增加：

```text
tushare>=1.4.24
duckdb>=1.4.0,<2.0
```

`.gitignore` 增加：

```text
*.duckdb
*.duckdb.wal
data/quant/
```

`api/main.py` 只增加 Router 导入和注册：

```python
from api.quant import router as quant_router

app.include_router(quant_router)
```

不得把量化端点代码粘贴进 `api/main.py`。

`docs/AI_CONTEXT.md` 增加：目录、Tushare 单一数据源、CLI 命令、API、DuckDB 路径、幸存者偏差、历史 ST 近似、日线保守撮合、无自动下单。`docs/ACCEPTANCE.md` 增加本卡验收命令。

## TDD 与验证任务

### 任务 1：依赖和路由

- [ ] 先写/更新 API 测试，导入 `api.main.app` 后断言 `/api/quant/data/status` 路由存在。
- [ ] 运行测试确认未注册时失败。
- [ ] 精确修改 requirements、gitignore 和 `api/main.py`。
- [ ] 安装依赖：`python -m pip install -r requirements.txt -r requirements-dev.txt`。
- [ ] 运行路由测试确认通过。

### 任务 2：性能基准

- [ ] 创建 `test_performance.py`，用固定随机种子生成 200 只股票、5 年日线，计算三组因子；使用 `time.perf_counter()` 断言小于 60 秒。
- [ ] 使用 `tracemalloc` 断言测试进程峰值低于 2 GB；在资源不足的 CI 上允许通过明确 marker 单独运行，但本机验收必须执行。
- [ ] 运行 `pytest tests/quant/test_performance.py -q -s` 并记录真实耗时和峰值。

### 任务 3：真实 Tushare smoke test

- [ ] 创建 `test_tushare_smoke.py`，使用 `pytest.mark.tushare_live`；没有 `TUSHARE_TOKEN` 时 skip。
- [ ] 测试只查询 5 个交易日的 `stock_basic` 抽样、交易日历、daily、adj_factor、daily_basic、stk_limit 和指数数据；断言字段与非空，不写生产 DuckDB。
- [ ] 运行 `pytest tests/quant/test_tushare_smoke.py -q -m tushare_live`。
- [ ] 确认 pytest 输出和日志没有 Token。

### 任务 4：全量回归

- [ ] 运行 `pytest tests/quant -q`。
- [ ] 运行 `pytest -q`，确认现有系统全部通过。
- [ ] 运行 `python -m core.quant.cli data init --db data/quant/quant.duckdb`。
- [ ] 使用 5 个交易日执行小范围同步、audit 和一个基准策略回测。
- [ ] 重复同一回测，比较 trade ledger、equity curve 和 metrics 哈希一致。
- [ ] 运行 `git diff --check`。

### 任务 5：文档与提交

- [ ] 更新 `docs/AI_CONTEXT.md` 和 `docs/ACCEPTANCE.md`，所有命令与实际 CLI 一致。
- [ ] 检查 `git status --short`，只暂存本卡文件。
- [ ] 提交：`git commit -m "feat: 接入 Tushare 量化回测平台"`。

## 最终交付回复

```text
量化平台第一版集成完成
Q0-Q7 commits: <列表>
quant tests: <通过数/耗时>
full tests: <通过数/耗时>
performance: <耗时/峰值内存>
Tushare smoke: <通过/跳过及原因>
reproducibility hash: <两次运行哈希>
known limitations: current-listed survivorship bias; namechange ST approximation; daily-bar fill model
```

## 验收

- 现有业务回归没有新增失败。
- Token 和 DuckDB 未进入 Git。
- API 只进行最小 Router 注册。
- 文档、命令和实际行为一致。
- 不包含自动交易能力。

