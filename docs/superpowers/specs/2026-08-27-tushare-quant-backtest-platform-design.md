# Tushare 量化回测平台总体建设计划书

> 日期：2026-08-27  
> 项目：JefferyFinanceExpert / PrivateFinanceExpert  
> 文档性质：总体设计、实施分解与 AI 交接基线  
> 当前状态：用户已确认设计；尚未开始业务代码实现

## 1. 建设目标

在现有 JefferyFinanceExpert 仓库内建设一个模块化、可复现、可扩展的 A 股日线量化回测内核。平台以 Tushare 2000 为唯一外部金融数据源，首批支持 B1、砖型图、双上五及其组合，并支持研究同一只股票在不同买入、卖出和参数组合下的历史表现。

平台运行时不调用大模型。指标、策略组合、撮合和参数搜索全部由确定性代码执行。AI 的职责仅限于开发、解释结果和辅助选择实验方向，不能进入回测计算链路。

### 1.1 第一版交付范围

- Tushare 历史数据全量回填、增量更新和数据质量审计。
- 版本化因子注册中心。
- JSON 策略规格、条件组合、排序和仓位配置。
- A 股日线撮合、持仓、费用、涨跌停、停牌、T+1 和整手模拟。
- 组合回测报告、交易流水和可复现实验记录。
- 单只股票的策略与参数寻优，包含滚动样本外验证。
- 命令行入口以及供未来页面调用的只读/任务型 API。
- 首批 B1、砖型图、双上五因子和基准策略。

### 1.2 第一版不包含

- 自动下单、券商交易接口、模拟盘跟单或实盘执行。
- 分钟、逐笔、盘口和涨跌停排队模型。
- 新的可视化页面。页面作为第二阶段消费者，不反向约束回测内核。
- 用大模型生成或执行策略代码。
- 基于财报、新闻或研报文本的因子。数据契约允许未来增加，但不进入首版。

## 2. 已确认业务口径

### 2.1 数据源

- 唯一外部金融数据源：Tushare Pro。
- 当前账户能力基线：2000 积分。
- Tushare MCP 仅供 AI 探索字段、验证权限和抽样校对。
- 项目自身通过 Tushare Python SDK/API 批量同步，回测不依赖 Codex 或 MCP。
- Tushare Token 只从本机环境变量 `TUSHARE_TOKEN` 读取，不进入源码、文档、日志和 Git。

### 2.2 股票池

- 仅包含当前正常上市、当前非 ST 的沪深主板 A 股。
- 排除创业板、科创板、北交所和当前 ST 股票。
- 不设市值门槛；市值只作为可选分析字段保存。
- 股票代码以 Tushare `ts_code` 为内部主键，展示层再映射为 6 位代码。
- 当前股票池会造成幸存者偏差：已经退市的股票不会进入样本，报告必须显示该偏差。

### 2.3 双上五 v1

信号日必须同时满足：

1. 最近 5 个交易日内至少一次出现 `close[t] > MA5[t]` 且 `close[t-1] <= MA5[t-1]`。
2. 当前收盘价仍高于 MA5。
3. 当前成交量大于包含当前日在内的 5 日平均成交量。

市值、MA20/MA60、换手率和近期涨停不属于双上五 v1 的硬条件。它们分别注册为独立因子，需要时由策略规格组合。

### 2.4 B1 和砖型图

- B1 v1 以现有 Z 哥公式为兼容基线，但每个子项独立输出，不能只保存最终命中结果。
- 白线：双重 EMA10。
- 黄线：MA14、MA28、MA57、MA114 的均值。
- B1 当前 5 项为：白线高于黄线、J<16、收盘价在黄线上、近 5 日出现 30 日均量 2.4 倍以上、收盘价不低于前收；4/5 为兼容命中口径。
- 原代码所称“阳线收盘”实际是“收盘不低于前收”，新平台统一使用后一个名称。
- 砖型图 v1 复用当前 4 日 HHV/LLV、通达信 SMA 和阈值 4 的公式。
- 砖型买入基础信号为绿转红且收盘价在黄线上；柱体强度大于 2/3 标记为强红。

## 3. 总体架构

```text
Tushare Pro API
      │
      ▼
数据采集与质量层 ── 原始数据 / 同步批次 / 质量问题
      │
      ▼
标准行情层 ── 单位统一 / 复权连续序列 / 交易状态 / 股票池
      │
      ├─────────────┐
      ▼             ▼
版本化因子层      实际交易约束层
      │             │
      └──────┬──────┘
             ▼
       策略规格与信号层
             │
             ▼
       撮合、账户与仓位层
             │
             ▼
       指标、报告与实验仓库
             │
       ┌─────┴─────┐
       ▼           ▼
      CLI          API
```

依赖方向必须保持单向：数据层不知道因子，因子不知道策略，策略不知道报告，API 只调用应用服务。禁止因子函数自行连接数据库，也禁止撮合引擎引用具体的 B1 或砖型实现。

## 4. 代码目录与职责

```text
core/quant/
  __init__.py
  config.py                 路径、运行参数与环境配置
  contracts.py              跨模块稳定协议；集成负责人单独维护
  errors.py                 领域异常
  data/
    provider.py             行情提供者抽象协议
    tushare_provider.py     Tushare SDK 适配器
    schema.py               DuckDB 建表和迁移
    repository.py           数据读写，不包含业务因子
    sync_service.py         全量/增量同步、断点与重试
    quality.py              数据质量规则
    adjustment.py           连续复权序列
    universe.py             股票池与逐日可交易状态
  factors/
    base.py                 FactorDefinition 与通用结果校验
    registry.py             因子注册和版本解析
    common.py               MA、收益率、量比等公共因子
    zg_b1.py                B1 子因子和兼容信号
    zg_brick.py             砖型子因子和兼容信号
    double_up_five.py       双上五 v1
    scoring.py              分项分数和组合分数
  strategy/
    models.py               Pydantic 策略规格
    loader.py               JSON 加载、校验和哈希
    evaluator.py            AND/OR/NOT 条件树与横截面排序
  engine/
    events.py               信号、订单、成交和公司行动事件
    costs.py                费用与滑点
    constraints.py          T+1、整手、停牌、涨跌停
    broker.py               日线撮合
    portfolio.py            现金、持仓、成本和净值
    backtest.py             时间推进与模块编排
  analytics/
    metrics.py              收益、风险和交易统计
    experiments.py          实验身份、版本和结果持久化
    report.py               JSON/Markdown 报告
    walk_forward.py         滚动训练、验证和测试切分
    optimizer.py            网格组合与单股模式寻优
  service.py                CLI/API 共享应用服务
  cli.py                    命令行入口

api/quant.py                独立 FastAPI Router
config/quant/defaults.json  默认撮合参数
config/quant/strategies/    受版本控制的策略 JSON
scripts/quant_sync.py       数据同步薄入口
tests/quant/                与现有业务隔离的量化测试
data/quant/quant.duckdb     本地可再生数据，不进入 Git
data/quant/runs/            大型运行产物，不进入 Git
```

现有 `core/zg_indicators.py` 作为公式来源保留。首版通过黄金样本测试确认新因子与现有结果一致，稳定后由 `core/quant/factors/` 成为回测权威实现；现有选股页面可以在独立迭代中改为调用同一因子服务。

## 5. Tushare 数据规划

### 5.1 接口清单

| 接口 | 用途 | 关键字段 | 2000 积分验证 |
|---|---|---|---|
| `stock_basic` | 当前证券主表和主板识别 | `ts_code,name,market,exchange,list_status,list_date` | 可用 |
| `trade_cal` | 交易日历 | `cal_date,is_open,pretrade_date` | 可用 |
| `daily` | 未复权日线 | OHLC、`pre_close,pct_chg,vol,amount` | 可用 |
| `adj_factor` | 复权连续序列 | `trade_date,adj_factor` | 可用 |
| `daily_basic` | 换手、量比、股本、市值和涨跌状态 | `turnover_rate,volume_ratio,*_share,*_mv,limit_status` | 可用 |
| `stk_limit` | 真实涨跌停价格 | `pre_close,up_limit,down_limit` | 可用 |
| `suspend_d` | 停复牌事件 | `suspend_type,suspend_timing` | 可用 |
| `namechange` | 历史名称和近似 ST 区间 | `name,start_date,end_date,change_reason` | 可用 |
| `index_daily` | 沪深 300、上证指数等基准 | OHLC、收益、量额 | 可用 |
| `stock_st` | 官方逐日 ST 列表 | `trade_date,type,type_name` | 无权限，不作为依赖 |

### 5.2 存储选择

量化数据独立存入 `data/quant/quant.duckdb`。DuckDB 适合千万级列式分析和批量窗口计算；现有 `data/market_data.sqlite` 继续服务当前页面、持仓和 AI 研报，第一版不迁移也不覆盖。

DuckDB 采用单写者协调：同步任务写库时不启动写结果的回测任务；多个回测进程只读行情，并把临时结果写入各自运行目录，最后由单一实验仓库协调器入库。并行开发时每个 AI 使用临时数据库，不共享本机生产数据库。

### 5.3 核心表

| 表 | 主键 | 说明 |
|---|---|---|
| `security_master` | `ts_code` | 当前证券信息、主板标记、当前 ST 标记 |
| `trade_calendar` | `exchange,cal_date` | 开休市和上一交易日 |
| `raw_daily` | `ts_code,trade_date` | Tushare 原始未复权行情 |
| `raw_adj_factor` | `ts_code,trade_date` | 原始复权因子 |
| `raw_daily_basic` | `ts_code,trade_date` | 每日换手、量比、股本、市值和涨跌状态 |
| `raw_stk_limit` | `ts_code,trade_date` | 每日涨跌停价格 |
| `raw_suspend` | `ts_code,trade_date,suspend_type` | 停复牌事件 |
| `raw_namechange` | `ts_code,start_date,name` | 名称变更和近似 ST 区间 |
| `raw_index_daily` | `ts_code,trade_date` | 基准指数日线 |
| `sync_run` | `run_id` | 接口、参数、状态、行数、校验和、错误 |
| `data_quality_issue` | `issue_id` | 严重度、表、证券、日期、规则和状态 |
| `factor_cache_manifest` | `factor_signature,data_version` | 因子缓存身份和文件位置 |
| `backtest_run` | `run_id` | 策略、数据、引擎版本和运行状态 |
| `trade_ledger` | `run_id,trade_id` | 订单、成交、费用和拒单原因 |
| `equity_curve` | `run_id,trade_date` | 现金、持仓市值、净值和基准 |
| `backtest_metric` | `run_id,metric_name` | 指标值和统计区间 |

原始表保留 Tushare 单位。标准读取层另行暴露：

- `volume_shares = vol * 100`，因为 `daily.vol` 单位为手。
- `amount_yuan = amount * 1000`，因为 `daily.amount` 单位为千元。
- `continuous_price = raw_price * adj_factor`，仅供收益率和技术指标计算。
- 委托成交、涨跌停和资产估值使用真实未复权价格。

### 5.4 历史范围和同步顺序

默认回填 `2010-01-01` 至当前数据日，命令参数可缩短或扩展。同步顺序固定为：

1. 当前证券主表和历史名称。
2. 上交所、深交所交易日历。
3. 按交易日分区同步 `daily`。
4. 同步同日 `adj_factor`、`daily_basic` 和 `stk_limit`。
5. 同步停复牌事件和基准指数。
6. 执行完整性、唯一性、单位和跨表一致性检查。
7. 只有分区全部通过质量门槛，才更新数据版本水位。

同步器使用 180 次/分钟的本地安全限速、指数退避和抖动；权限错误与参数错误直接失败，不做无意义重试。每个接口按 `sync_run` 记录参数和水位，重复运行必须幂等。

### 5.5 数据质量门槛

阻断回测的数据问题：

- 主键重复。
- OHLC 非有限值或 `low > min(open,close)`、`high < max(open,close)`。
- 成交量或成交额为负。
- 开市日的证券数据缺失且无法由停牌、上市日期解释。
- 缺少信号窗口内复权因子。
- 原始价格超出当日涨跌停价格且不属于数据修订白名单。
- 数据同步批次没有完成标记。

告警但可运行的问题：

- `namechange` 无法完整还原官方逐日 ST 状态。
- 个别非关键 `daily_basic` 字段缺失。
- 基准指数某日缺失，但股票行情完整。

## 6. 股票池与可交易状态

股票池构建分为两个阶段：

1. 静态候选池：`list_status=L`、`market=主板`、交易所为 SSE/SZSE、当前名称不含 ST，并用主板代码前缀做防御性校验。
2. 逐日市场可交易状态：交易日已经上市、存在行情、未停牌，并具备涨跌停和复权数据。
3. 逐日开仓资格：市场可交易，且当日历史名称不含 ST/＊ST/SST。市场可交易和开仓资格必须是两个字段，避免股票进入 ST 后连风险卖出都被错误阻止。

由于 `stock_st` 无权限，历史 ST 由 `namechange` 近似。近似区间内 `is_entry_eligible=False`，但只要没有停牌或跌停锁死仍允许卖出；持仓在名称进入 ST 区间后生成风险退出信号，等待首个可卖交易日执行。报告标记 `historical_st_source=namechange_approx`。

当前非 ST、当前上市股票池不会补入已退市股票，因此所有报告固定展示 `survivorship_bias=current_listed_universe`。

## 7. 因子注册中心

### 7.1 因子协议

每个因子声明：

- 唯一名称，例如 `zg.b1.j_oversold`。
- 语义版本，例如 `1.0.0`。
- 参数及默认值。
- 依赖字段与最小回看窗口。
- 输出列、数据类型和空值语义。
- 计算函数，只接收标准行情 DataFrame 和显式参数。

因子不得访问数据库、环境变量、系统时间或网络。相同输入、参数和版本必须产生逐位一致的结果。

因子签名由 `name + version + canonical_params + input_data_version` 计算。缓存只按签名复用，修改公式必须升级版本，禁止静默覆盖历史结果。

### 7.2 首批公共因子

- MA5、MA20、MA60、MA114。
- 收益率、当日涨幅、N 日涨幅。
- 成交量 MA5/MA10/MA30 和量比。
- 换手率及其 5 日平均。
- 当日涨停、近 N 日涨停。
- 收盘价上穿/下穿均线和距均线百分比。
- 白线、黄线、K、D、J。
- 砖值、红绿状态、颜色切换、连续柱数和柱体强度。

### 7.3 B1 v1 输出

`zg.b1.v1` 至少输出以下列：

- `white_above_yellow`
- `j_value`
- `j_below_16`
- `close_above_yellow`
- `max_volume_ratio_30d_in_5d`
- `volume_spike_2_4x`
- `close_not_below_previous_close`
- `passed_count`
- `compat_hit_4_of_5`
- `score_0_100`

兼容命中用于复刻现有选股，连续分数用于横截面排序和权重研究，两者不能混为一个字段。

### 7.4 砖型图 v1 输出

`zg.brick.v1` 输出：

- `brick_value`
- `is_red`
- `green_to_red`
- `red_to_green`
- `red_count`
- `green_count`
- `strength`
- `close_above_yellow`
- `basic_entry_signal`
- `strong_entry_signal`
- `score_0_100`

### 7.5 双上五 v1 输出

`price_volume.double_up_five.v1` 输出：

- `crossed_ma5_today`
- `crossed_ma5_within_5d`
- `days_since_cross`
- `close_above_ma5`
- `distance_to_ma5_pct`
- `volume_ma5`
- `volume_ratio_ma5`
- `volume_above_ma5`
- `daily_return_pct`
- `hit`
- `score_0_100`

### 7.6 初始评分假设

B1、砖型图、双上五三个主项在组合总分中各占 `1/3`。这只是首个可回测基线，不是已经证明有效的最终权重。

主项内部初始权重：

| 主项 | 子项 | 权重 |
|---|---|---:|
| B1 | 量能结构 | 30% |
| B1 | J 值超卖程度 | 25% |
| B1 | 白线/黄线趋势 | 20% |
| B1 | 价格在黄线上方 | 15% |
| B1 | 收盘相对前收 | 10% |
| 砖型图 | 绿转红新鲜度 | 30% |
| 砖型图 | 柱体强度 | 30% |
| 砖型图 | 价格在黄线上方 | 20% |
| 砖型图 | 红柱连续性 | 10% |
| 砖型图 | 当日涨幅不过热 | 10% |
| 双上五 | 上穿新鲜度 | 30% |
| 双上五 | 当前量/MA5 量比 | 35% |
| 双上五 | 价格距 MA5 不过度扩张 | 20% |
| 双上五 | 当日涨幅不过热 | 15% |

量比采用单调但封顶的初始评分：1 倍以下为 0，2.5 倍达到满分，超过 2.5 倍不继续提高，避免极端放量无限抬分。当日涨幅初始评分在 0% 至 3% 区间最高，3% 至 9.5% 逐步下降，达到涨停附近为 0。具体拐点全部进入策略参数，由样本外回测比较，不能写死成投资结论。

## 8. 策略规格与组合

策略采用受版本控制的 JSON，不允许执行任意 Python 表达式。条件树只支持注册过的因子、比较运算、AND、OR 和 NOT。

示例：

```json
{
  "strategy_id": "zg_combo_v1",
  "version": "1.0.0",
  "universe": "current_mainboard_non_st",
  "factors": [
    {"name": "zg.b1.v1", "version": "1.0.0", "params": {}},
    {"name": "zg.brick.v1", "version": "1.0.0", "params": {}},
    {"name": "price_volume.double_up_five.v1", "version": "1.0.0", "params": {}}
  ],
  "entry": {
    "all": [
      {"field": "price_volume.double_up_five.v1.hit", "op": "eq", "value": true},
      {"field": "composite_score", "op": "gte", "value": 65}
    ]
  },
  "ranking": {"field": "composite_score", "direction": "desc"},
  "exit_profile": "trend_risk_v1",
  "portfolio": {"max_positions": 10, "target_weight": 0.1},
  "execution": {"signal_at": "close", "fill_at": "next_open"}
}
```

策略加载后生成规范化 JSON 和 SHA-256 哈希。相同数据版本、策略哈希、引擎版本和随机种子必须返回相同运行身份。

首批实验矩阵固定包含：

- B1 单独入场。
- 强砖单独入场。
- 双上五单独入场。
- 三种两两组合。
- 三项同时命中。
- 三项各占 1/3 的总分排序入场。
- 每种入场分别搭配统一退出、MA20 退出和砖型反转退出，用于识别收益到底来自买点还是卖点。

## 9. 撮合、卖出和仓位

### 9.1 时间规则

- 只使用交易日 t 收盘及之前可见的数据生成信号。
- 默认在 t+1 开盘撮合，避免使用当日收盘价成交造成前视偏差。
- 当日买入的股票遵守 T+1，下一交易日前不能卖出。
- 股数向下取整到 100 股整手。

### 9.2 无法成交

- 停牌：不成交。
- 买入价达到或超过涨停且市场锁死：不成交。
- 卖出价达到或低于跌停且市场锁死：不成交。
- 价格、涨跌停或复权数据被质量门槛阻断：不成交。
- 普通入场订单当日未成交即失效；风险退出订单保持待卖状态，直到首个允许卖出的交易日。

日线数据无法准确还原涨跌停队列和盘中成交顺序，因此首版采用保守模型，并在报告中标记 `daily_bar_fill_model=conservative_next_open`。

### 9.3 费用

费用参数全部配置化并写入报告：佣金率、最低佣金、卖出印花税、过户费和滑点。`defaults.json` 提供初始模拟值，但每次运行必须完整持久化实际采用值，不能依赖代码中的隐式默认。

### 9.4 基准退出策略

`trend_risk_v1` 采用以下 OR 条件：

1. 收盘价连续 2 个交易日低于 MA20，下一开盘退出。
2. 相对真实成交成本亏损达到 7%，生成风险退出。
3. 浮盈达到 10% 后启用 10% 的收盘价回撤跟踪止盈。
4. 持有满 60 个交易日，下一开盘退出。
5. 股票进入近似历史 ST 区间，生成风险退出。

这些参数是比较实验的统一基线。砖型策略另提供 `brick_reversal_v1`，在红转绿时退出；双上五另提供 `ma5_failure_v1`，连续 2 日收盘低于 MA5 时退出。所有退出规则都必须与入场规则解耦，以便交叉比较。

### 9.5 组合仓位

初始组合配置：总资金可配置、最多 10 只、等权目标 10%、单日按分数从高到低分配，现金不足时不融资。首版不做行业约束、融券、杠杆或日内做 T。

单股寻优使用独立账户，每次只持有目标股票，以固定目标仓位比较不同策略，避免横截面资金竞争污染“股性”结论。

## 10. 评估与实验可复现性

每次运行保存：

- 数据截止日期、数据版本和质量报告哈希。
- 当前股票池快照哈希。
- 因子名称、版本、参数和缓存签名。
- 策略规范、退出配置和策略哈希。
- 引擎版本、费用、滑点、初始资金和随机种子。
- 全部信号、订单、拒单、成交、每日持仓和净值。

标准指标：

- 总收益、年化收益、年化波动、Sharpe、Sortino、Calmar。
- 最大回撤、回撤持续时间、恢复时间。
- 相对沪深 300 的超额收益、信息比率和胜出月份比例。
- 交易次数、胜率、胜率置信下界、盈亏比、Profit Factor、期望收益。
- 平均持有期、换手率、资金利用率和最大同时持仓。
- 因停牌、涨跌停、T+1、数据质量而拒绝或延迟的订单数量。

报告首页必须展示以下限制：当前上市股票池幸存者偏差、历史 ST 为名称近似、日线保守成交模型、费用参数和样本期。

## 11. 单股“股性”寻优

单股寻优不是在全历史上挑最高胜率，而是寻找在不同时间段仍然稳定的策略模式。

流程：

1. 根据可用历史建立滚动窗口：3 年训练、1 年验证、1 年测试，窗口每年向前滚动。
2. 在训练段枚举因子组合、阈值和退出参数。
3. 在验证段排序和淘汰过拟合组合。
4. 锁定候选后只在测试段评估，不使用测试段重新调参。
5. 汇总各窗口稳定性，输出“稳健候选”，不输出“必胜策略”。

最低统计门槛：全样本至少 30 笔交易，每个测试窗口至少 8 笔；不满足时结果标为证据不足。相邻参数变化导致结果剧烈反转的组合判为不稳定。

排序目标不是单一胜率，初始综合目标由样本外 Calmar、Profit Factor、年化收益、胜率置信下界和跨窗口稳定性组成。用户查看时仍单独展示最高胜率组合，但平台必须同时显示交易次数、最大回撤和样本外表现。

## 12. CLI 与 API

### 12.1 CLI

```powershell
python -m core.quant.cli data init
python -m core.quant.cli data backfill --start 20100101 --end 20260827
python -m core.quant.cli data sync
python -m core.quant.cli data audit --start 20100101 --end 20260827
python -m core.quant.cli backtest run --strategy config/quant/strategies/zg_combo_v1.json
python -m core.quant.cli optimize stock --code 600519.SH --strategy-space config/quant/strategies/zg_stock_search_v1.json
python -m core.quant.cli experiment show --run-id <运行编号>
```

所有命令返回非零退出码表示失败，并输出结构化日志；日志不得包含 Token。

### 12.2 API

- `POST /api/quant/backtests`：提交回测任务。
- `GET /api/quant/backtests/{run_id}`：任务状态与摘要。
- `GET /api/quant/backtests/{run_id}/report`：完整结构化报告。
- `POST /api/quant/optimizations/stocks/{ts_code}`：提交单股寻优。
- `GET /api/quant/optimizations/{run_id}`：寻优状态和候选结果。
- `GET /api/quant/data/status`：数据水位和质量状态。

API 调用 `core.quant.service`，不能直接查询 DuckDB 或实现回测逻辑。后台任务第一版使用现有进程内任务模式；长任务状态持久化，服务重启后能识别未完成任务并标记为中断。

## 13. 错误处理和可观测性

- 网络超时、限流和服务端错误：带抖动的指数退避，达到上限后记录失败分区。
- 无权限和参数错误：立即失败，并列出接口名，不反复重试。
- 重复数据：阻断该分区晋级标准层。
- 因子缺失窗口：输出空值和明确原因，不把空值当 False。
- 策略引用未知因子或字段：加载阶段失败，不启动回测。
- 回测中断：保存最后完成交易日和运行状态，不产生“成功”报告。
- 所有任务使用 `run_id` 贯穿同步、因子、回测和报告日志。

## 14. 测试策略

### 14.1 单元测试

- Tushare 字段和单位转换。
- 股票池、主板、ST 名称区间和上市日期。
- 复权连续性和原始成交价隔离。
- 每个公共因子、B1、砖型图和双上五边界。
- 条件树、策略哈希和非法配置拒绝。
- T+1、整手、费用、停牌、涨跌停和订单持久性。
- 收益、回撤和交易指标的已知答案样本。

### 14.2 防前视专项测试

- 将同一行情截断到 t 日，t 日因子值必须与完整数据集中的 t 日值一致。
- t 日信号不得在 t 日收盘成交。
- 修改 t+1 之后的数据不能改变 t 日信号。
- 复权计算不得读取回测结束日之后的因子。
- 退出信号和成交日期必须相差至少一个可交易时点。

### 14.3 集成测试

- 使用临时 DuckDB 和伪 Tushare Provider 完成全量、增量、重试和幂等测试。
- 使用人工构造的 3 只股票、60 个交易日数据跑通完整交易流水。
- Tushare 真实接口只作为显式启用的 smoke test，不进入默认 CI。
- 旧 `zg_indicators` 与新因子对同一黄金样本逐列比对。

### 14.4 第一版验收标准

- 相同数据和策略重复运行，交易流水、净值和指标完全一致。
- 所有首批因子均有黄金样本和截断不变性测试。
- 停牌、涨停买不到、跌停卖不出、T+1 和最低佣金均有可读测试案例。
- 增量同步重复执行不增加重复行。
- 任一质量阻断会阻止正式回测，而不是静默降级。
- 200 只股票、5 年日线、三组首批因子的基准测试在当前机器上 60 秒内完成，峰值内存低于 2 GB。
- 报告明确显示四项限制：幸存者偏差、历史 ST 近似、日线撮合、费用参数。
- 全量 pytest 通过，且不改变现有页面和 AI 研报行为。

## 15. 多 AI 并行开发方案

### 15.1 原则

1. 契约先行：`core/quant/contracts.py`、数据表字段和策略 JSON Schema 先由一个负责人冻结。
2. 单文件单写者：同一阶段一个文件只能由一个 AI 所有。
3. 每个工作包使用独立 `codex/quant-*` 分支或 Git worktree。
4. 每个 AI 使用自己的临时 DuckDB，禁止并发写 `data/quant/quant.duckdb`。
5. 工作包必须带独立测试和独立 commit，不夹带工作区原有修改。
6. 公共依赖、`api/main.py` 和文档索引由集成负责人统一修改。

### 15.2 工作包与文件所有权

| 工作包 | 可并行时机 | 独占目录/文件 | 产出 |
|---|---|---|---|
| Q0 契约基线 | 最先、串行 | `core/quant/contracts.py`、策略 Schema、测试夹具协议 | 稳定跨模块接口 |
| Q1 数据平台 | Q0 后 | `core/quant/data/`、`scripts/quant_sync.py`、`tests/quant/data/` | 同步、存储、质量、股票池 |
| Q2 因子平台 | Q0 后 | `core/quant/factors/`、`tests/quant/factors/` | 公共因子、B1、砖型、双上五 |
| Q3 策略平台 | Q0 后 | `core/quant/strategy/`、`config/quant/strategies/`、`tests/quant/strategy/` | JSON 策略与条件树 |
| Q4 撮合引擎 | Q0 后 | `core/quant/engine/`、`tests/quant/engine/` | 订单、成交、账户和约束 |
| Q5 分析寻优 | Q0 后 | `core/quant/analytics/`、`tests/quant/analytics/` | 指标、报告、walk-forward、optimizer |
| Q6 应用集成 | Q1-Q5 后 | `core/quant/service.py`、`core/quant/cli.py`、`api/quant.py`、集成测试 | 端到端 CLI/API |
| Q7 仓库集成 | Q6 后、串行 | `requirements*.txt`、`.gitignore`、`api/main.py`、`docs/AI_CONTEXT.md` | 依赖、路由和交接文档 |

Q1 至 Q5 可以同步开工，因为它们只依赖 Q0 协议和共享测试夹具。任何需要改动 Q0 契约的请求先提交契约变更提案，由集成负责人升级协议版本，再由受影响工作包适配；禁止直接跨目录修改别人的实现。

### 15.3 建议合并顺序

1. Q0 契约基线。
2. Q1 至 Q5，顺序不限，但每次合并运行协议测试。
3. Q6 端到端应用集成。
4. Q7 仓库入口和文档集成。
5. 全量回归、性能基准和一次真实 Tushare 小范围 smoke test。

## 16. 阶段里程碑

### M0：契约与样本冻结

- 冻结目录、协议、数据字典、策略 Schema 和黄金样本。
- 产出不连接网络的契约测试。

### M1：可信数据底座

- 完成 DuckDB、Tushare Provider、2010 年以来回填、增量同步和审计。
- 产出可查询的数据版本和质量报告。

### M2：可复用因子

- 完成公共因子、B1、砖型图、双上五和因子缓存。
- 与现有公式完成黄金样本对齐。

### M3：可信交易模拟

- 完成策略条件树、卖出规则、组合账户和 A 股交易约束。
- 通过防前视和已知答案测试。

### M4：研究闭环

- 完成报告、实验仓库、组合实验矩阵和单股 walk-forward 寻优。
- 产出第一份带偏差声明的正式回测报告。

### M5：应用接入

- 完成 CLI、API、任务状态、文档和现有应用的最小路由接入。
- 页面建设可以基于稳定 API 独立开始。

## 17. 风险与处理

| 风险 | 影响 | 处理 |
|---|---|---|
| 当前上市股票池产生幸存者偏差 | 夸大历史表现 | 报告强制标记；升级数据权限后再增加逐日历史股票池 |
| `stock_st` 无权限 | 历史 ST 状态不完整 | `namechange` 近似、禁止冒充官方列表、报告显示来源 |
| 日线无法模拟涨跌停队列 | 成交结果偏乐观或偏悲观 | 使用保守 next-open 模型并统计拒单 |
| 参数组合过多 | 过拟合 | walk-forward、最终留出集、最小交易次数、参数稳定性检查 |
| 多 AI 修改共享文件 | 合并冲突和接口漂移 | Q0 契约冻结、文件所有权、独立 worktree、集成负责人 |
| DuckDB 多进程写冲突 | 数据库锁和损坏风险 | 单写者、回测只读、结果先写独立运行目录 |
| 旧选股规则与新口径不同 | 页面与回测结论不一致 | 因子版本化；迁移页面另立任务，不静默替换 |
| Tushare 限流或接口变更 | 同步中断 | Provider 隔离、限速、断点、接口契约测试 |

## 18. 其他 AI 接手清单

接手 AI 按以下顺序阅读：

1. `docs/AI_CONTEXT.md`：项目红线和当前架构。
2. 本计划书：量化平台的唯一设计基线。
3. `.planning/2026-08-27-tushare-quant-backtest-plan/findings.md`：调研证据和现有代码偏差。
4. `core/zg_indicators.py` 与 `core/zg_screen.py`：只作为旧公式和迁移参考，不把旧筛选器当新平台契约。
5. 执行 `git status --short`，保留所有既有未提交修改。

接手时必须确认：

- 没有把 Tushare Token 写入仓库。
- 没有添加自动下单或券商交易能力。
- 没有恢复已经被用户删除的市值、MA20/MA60、换手率等双上五硬条件。
- 新增因子有版本、参数、回看窗口、空值语义和防前视测试。
- 自己只修改被分配工作包的文件。
- 完成后提供测试命令、真实输出和 commit 范围。

## 19. 实施前置条件

本计划书已由用户确认。逐任务、逐文件、TDD 粒度的实现计划位于 `docs/superpowers/plans/2026-08-27-tushare-quant-backtest-platform.md`，独立委派任务卡位于 `docs/superpowers/tasks/quant/`。
