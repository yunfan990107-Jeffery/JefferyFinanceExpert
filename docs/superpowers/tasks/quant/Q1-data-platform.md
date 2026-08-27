# Q1：Tushare 数据平台

> Q0 合并后可与 Q2-Q5 并行。只修改本卡文件，不实现因子、策略或撮合。

## 目标

实现 Tushare Provider、DuckDB 原始仓库、标准行情读取、全量/增量同步、质量门槛、复权和当前主板股票池。

## 文件所有权

- 创建：`core/quant/data/__init__.py`
- 创建：`core/quant/data/provider.py`
- 创建：`core/quant/data/tushare_provider.py`
- 创建：`core/quant/data/schema.py`
- 创建：`core/quant/data/repository.py`
- 创建：`core/quant/data/sync_service.py`
- 创建：`core/quant/data/quality.py`
- 创建：`core/quant/data/adjustment.py`
- 创建：`core/quant/data/universe.py`
- 创建：`scripts/quant_sync.py`
- 创建：`tests/quant/data/test_provider.py`
- 创建：`tests/quant/data/test_repository.py`
- 创建：`tests/quant/data/test_sync_service.py`
- 创建：`tests/quant/data/test_quality.py`
- 创建：`tests/quant/data/test_adjustment.py`
- 创建：`tests/quant/data/test_universe.py`

禁止修改 Q0 契约、requirements、API 和现有 `data_fetcher.py`。

## 接口要求

`provider.py`：

```python
class MarketDataProvider(Protocol):
    def stock_basic(self) -> pd.DataFrame: ...
    def trade_calendar(self, start: date, end: date) -> pd.DataFrame: ...
    def name_changes(self) -> pd.DataFrame: ...
    def daily(self, trade_date: date) -> pd.DataFrame: ...
    def adj_factor(self, trade_date: date) -> pd.DataFrame: ...
    def daily_basic(self, trade_date: date) -> pd.DataFrame: ...
    def stock_limits(self, trade_date: date) -> pd.DataFrame: ...
    def suspensions(self, trade_date: date) -> pd.DataFrame: ...
    def index_daily(self, ts_code: str, start: date, end: date) -> pd.DataFrame: ...
```

`TushareProvider` 构造函数接收 `token: str | None`、`calls_per_minute=180`、可注入的 `client` 和 `clock`。Token 为空时读取 `TUSHARE_TOKEN`；仍为空则抛 `QuantError`。无权限/参数错误不重试；超时、限流和 5xx 最多重试 4 次。

`repository.py` 必须提供：

```python
class QuantRepository:
    def initialize(self) -> None: ...
    def upsert_frame(self, table: str, frame: pd.DataFrame) -> int: ...
    def begin_sync_run(self, endpoint: str, request: Mapping[str, object]) -> str: ...
    def finish_sync_run(self, run_id: str, status: str, row_count: int, error: str | None = None) -> None: ...
    def data_version(self) -> str: ...
    def load_standard_bars(self, start: date, end: date, ts_codes: Sequence[str] | None = None) -> pd.DataFrame: ...
    def load_trade_dates(self, start: date, end: date) -> list[date]: ...
    def save_quality_issues(self, issues: Sequence[Mapping[str, object]]) -> None: ...
```

标准行情返回 Q0 `STANDARD_BAR_COLUMNS`，按 `trade_date,ts_code` 稳定排序。原始成交量和成交额的标准转换固定为 `vol * 100` 和 `amount * 1000`；连续价格为对应原始 OHLC 乘当日 `adj_factor`。`is_tradable` 只描述市场是否能成交；`is_entry_eligible` 再叠加主板、当前股票池和近似历史 ST 过滤。

## DuckDB 表

`schema.py` 维护整数 `SCHEMA_VERSION = 1` 和幂等建表语句，至少创建：

```text
security_master(ts_code PK, symbol, name, market, exchange, list_status,
                list_date, delist_date, is_current_st, updated_at)
trade_calendar(exchange, cal_date, is_open, pretrade_date, PK(exchange,cal_date))
raw_daily(ts_code, trade_date, open, high, low, close, pre_close, change,
          pct_chg, vol, amount, PK(ts_code,trade_date))
raw_adj_factor(ts_code, trade_date, adj_factor, PK(ts_code,trade_date))
raw_daily_basic(ts_code, trade_date, close, turnover_rate, turnover_rate_f,
                volume_ratio, total_share, float_share, free_share, total_mv,
                circ_mv, limit_status, PK(ts_code,trade_date))
raw_stk_limit(ts_code, trade_date, pre_close, up_limit, down_limit,
              PK(ts_code,trade_date))
raw_suspend(ts_code, trade_date, suspend_timing, suspend_type,
            PK(ts_code,trade_date,suspend_type))
raw_namechange(ts_code, name, start_date, end_date, ann_date, change_reason,
               PK(ts_code,start_date,name))
raw_index_daily(ts_code, trade_date, open, high, low, close, pre_close,
                change, pct_chg, vol, amount, PK(ts_code,trade_date))
sync_run(run_id PK, endpoint, request_json, started_at, finished_at,
         status, row_count, error)
data_quality_issue(issue_id PK, severity, rule_name, table_name, ts_code,
                   trade_date, detail, run_id, created_at)
schema_meta(schema_version, applied_at)
```

Q1 同时实现 Q0 `ExperimentStore` 的 DuckDB 适配所需结果表和方法，但不计算指标：`backtest_run`、`trade_ledger`、`equity_curve`、`backtest_metric`。

## TDD 任务

### 任务 1：Provider

- [ ] 先写 `test_provider.py`：缺 Token 抛错；每个方法调用正确 Tushare 接口和字段；日期输出为 `date`；重试只针对可重试错误；错误文本不含 Token。
- [ ] 运行 `pytest tests/quant/data/test_provider.py -q`，确认失败。
- [ ] 实现 `provider.py` 与 `tushare_provider.py`，使用注入 fake client 完成测试，不访问网络。
- [ ] 运行同一测试并确认通过。

### 任务 2：Schema 与 Repository

- [ ] 先写 `test_repository.py`：临时 DuckDB 初始化两次不报错；相同主键重复 upsert 不增行；标准单位和连续价格正确；日期与股票排序稳定。
- [ ] 运行测试确认失败。
- [ ] 实现 `schema.py` 和 `repository.py`；表名必须使用固定白名单，不能把调用方字符串直接拼入 SQL。
- [ ] 运行测试确认通过。

### 任务 3：同步与幂等

- [ ] 先写 `test_sync_service.py`：给定 3 个交易日，按固定顺序调用 daily/adj/basic/limit/suspend；第二次运行行数不变；中间接口失败时水位不晋级；已完成分区不重复请求。
- [ ] 运行测试确认失败。
- [ ] 实现 `sync_service.py`，提供 `backfill(start,end)`、`sync_latest(end=None)`、`sync_metadata()`。
- [ ] 运行测试确认通过。

### 任务 4：质量与复权

- [ ] 先写 `test_quality.py` 和 `test_adjustment.py`：重复主键、非法 OHLC、负量额、缺复权因子为 blocker；非关键 daily_basic 缺失为 warning；修改未来复权因子不改变截断到 t 的结果。
- [ ] 运行测试确认失败。
- [ ] 实现 `quality.py` 和 `adjustment.py`；blocker 通过 `DataQualityError` 阻止标准读取。
- [ ] 运行测试确认通过。

### 任务 5：股票池

- [ ] 先写 `test_universe.py`：只保留 SSE/SZSE 主板、当前 L、当前非 ST；排除 300/688/8 开头；不检查市值；namechange 的 ST 区间令当日 `is_entry_eligible=False`，但在未停牌时 `is_tradable=True`。
- [ ] 运行测试确认失败。
- [ ] 实现 `universe.py`，主板同时校验 `market == "主板"`、交易所和主板前缀。
- [ ] 运行测试确认通过。

### 任务 6：薄脚本与提交

- [ ] 创建 `scripts/quant_sync.py`，只解析 `init|metadata|backfill|sync|audit` 参数并调用数据服务，不包含 SQL 或 Tushare 逻辑。
- [ ] 运行 `pytest tests/quant/data -q`。
- [ ] 运行 `git diff --check`。
- [ ] 只暂存本卡文件并提交：`git commit -m "feat: 建立 Tushare 量化数据平台"`。

## 验收

- 无网络默认测试全部通过。
- 临时数据库幂等同步通过。
- 标准行情列与 Q0 契约完全一致。
- 不过滤市值，不调用 `stock_st`。
- 历史 ST 明确标记为 `namechange_approx`。
