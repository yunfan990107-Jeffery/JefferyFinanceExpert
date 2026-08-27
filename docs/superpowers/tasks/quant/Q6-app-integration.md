# Q6：量化平台应用集成

> 仅在 Q1-Q5 全部合并且各自测试通过后开始。连接现有模块，不修改 `api/main.py` 和 requirements。

## 目标

把数据、因子、策略、撮合和分析连接成可执行服务，提供 CLI、独立 FastAPI Router、持久任务状态和端到端测试。

## 文件所有权

- 创建：`core/quant/config.py`
- 创建：`core/quant/service.py`
- 创建：`core/quant/cli.py`
- 创建：`api/quant.py`
- 创建：`tests/quant/integration/test_service.py`
- 创建：`tests/quant/integration/test_cli.py`
- 创建：`tests/quant/integration/test_quant_api.py`
- 创建：`tests/quant/integration/test_end_to_end.py`

禁止修改 Q1-Q5 内部文件；发现接口不一致时先提交契约差异，不在集成任务中重写别人模块。

## 配置

`config.py` 定义不可变 `QuantSettings`：

```python
@dataclass(frozen=True)
class QuantSettings:
    db_path: Path
    runs_path: Path
    tushare_token: str | None
    calls_per_minute: int = 180

    @classmethod
    def from_env(cls) -> "QuantSettings": ...
```

默认数据库为项目根目录 `data/quant/quant.duckdb`，运行目录为 `data/quant/runs`。`repr` 和日志不能包含 Token。

## Service

`service.py` 提供：

```python
class QuantService:
    def initialize_data(self) -> Mapping[str, object]: ...
    def sync_data(self, start: date | None = None, end: date | None = None) -> Mapping[str, object]: ...
    def audit_data(self, start: date, end: date) -> Mapping[str, object]: ...
    def submit_backtest(self, strategy_path: Path, start: date, end: date) -> str: ...
    def execute_backtest(self, run_id: str, strategy_path: Path,
                         start: date, end: date) -> None: ...
    def submit_stock_optimization(self, ts_code: str, search_path: Path,
                                  start: date, end: date) -> str: ...
    def execute_stock_optimization(self, run_id: str, ts_code: str,
                                   search_path: Path, start: date, end: date) -> None: ...
    def data_status(self) -> Mapping[str, object]: ...
    def run_status(self, run_id: str) -> Mapping[str, object]: ...
    def run_report(self, run_id: str) -> Mapping[str, object]: ...
```

`submit_*` 只创建 queued 运行并立即返回 run_id；`execute_*` 执行计算。CLI submit 后同步 execute 并等待，API submit 后把 execute 放入后台任务。`execute_backtest` 固定流程：验证数据质量和水位 → 加载股票池/标准行情 → 解析策略 → 计算并按索引合并因子 → 构造 composite_score → 生成候选和退出信号 → 回测 → 指标 → 实验落库 → 报告。任何一步失败都把运行状态写为 failed，不能生成成功报告。

## CLI

`python -m core.quant.cli` 支持：

```text
data init --db PATH
data backfill --start YYYYMMDD --end YYYYMMDD
data sync [--end YYYYMMDD]
data audit --start YYYYMMDD --end YYYYMMDD
backtest run --strategy PATH --start YYYYMMDD --end YYYYMMDD
optimize stock --code 600519.SH --strategy-space PATH --start YYYYMMDD --end YYYYMMDD
experiment show --run-id ID
```

成功退出码 0；配置、质量和运行错误退出码 2；意外错误退出码 1。stdout 输出 JSON，stderr 输出无密钥错误摘要。

## API

`api/quant.py` 创建 `router = APIRouter(prefix="/api/quant", tags=["quant"])`，端点：

- `POST /backtests`
- `GET /backtests/{run_id}`
- `GET /backtests/{run_id}/report`
- `POST /optimizations/stocks/{ts_code}`
- `GET /optimizations/{run_id}`
- `GET /data/status`

POST 使用进程内后台任务启动同步计算，立即返回 `202` 和 run_id。测试通过依赖注入替换 QuantService，不访问真实网络和数据库。

## TDD 任务

### 任务 1：设置和服务失败生命周期

- [ ] 先写 `test_service.py`：环境路径解析、Token 不出现在 repr；数据质量 blocker 时回测不启动；任一步异常会 finish_run(failed)。
- [ ] 运行测试确认失败。
- [ ] 实现 `config.py` 和 QuantService 骨架。
- [ ] 运行测试确认通过。

### 任务 2：端到端内核

- [ ] 在 `test_end_to_end.py` 用临时 DuckDB、fake provider 和 3 股票 60 日样本，从同步跑到 JSON 报告；重复运行断言交易和指标一致。
- [ ] 运行测试确认失败。
- [ ] 完成 `service.py` 模块连接，不把业务逻辑复制进 service。
- [ ] 运行测试确认通过。

### 任务 3：CLI

- [ ] 先写 `test_cli.py`：每个子命令参数、退出码、JSON stdout、无 Token 错误；通过 monkeypatch service。
- [ ] 运行测试确认失败。
- [ ] 实现 `cli.py`。
- [ ] 运行测试确认通过。

### 任务 4：API

- [ ] 先写 `test_quant_api.py`：POST 返回 202/run_id；状态、报告、404、服务失败；依赖替换后不连接生产数据。
- [ ] 运行测试确认失败。
- [ ] 实现 `api/quant.py`，不得导入 `api.main`。
- [ ] 运行 `pytest tests/quant/integration -q`。
- [ ] 运行 `pytest tests/quant -q`。
- [ ] 运行 `git diff --check`。
- [ ] 只提交本卡文件：`git commit -m "feat: 集成量化回测 CLI 与 API"`。

## 验收

- 端到端测试无网络。
- service 只编排，不复制各模块算法。
- API Router 可独立挂载测试。
- 所有失败状态可查询，不产生假成功报告。
