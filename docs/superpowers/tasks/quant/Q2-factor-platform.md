# Q2：版本化因子平台

> Q0 合并后可与 Q1、Q3-Q5 并行。只接受 DataFrame，不访问数据库、网络、环境变量或系统时间。

## 目标

实现公共因子、B1 v1、砖型图 v1、双上五 v1、连续评分和因子注册中心，并用黄金样本和截断不变性测试消除前视偏差。

## 文件所有权

- 创建：`core/quant/factors/__init__.py`
- 创建：`core/quant/factors/base.py`
- 创建：`core/quant/factors/registry.py`
- 创建：`core/quant/factors/common.py`
- 创建：`core/quant/factors/zg_b1.py`
- 创建：`core/quant/factors/zg_brick.py`
- 创建：`core/quant/factors/double_up_five.py`
- 创建：`core/quant/factors/scoring.py`
- 创建：`tests/quant/factors/conftest.py`
- 创建：`tests/quant/factors/test_registry.py`
- 创建：`tests/quant/factors/test_common.py`
- 创建：`tests/quant/factors/test_b1.py`
- 创建：`tests/quant/factors/test_brick.py`
- 创建：`tests/quant/factors/test_double_up_five.py`
- 创建：`tests/quant/factors/test_scoring.py`
- 创建：`tests/quant/factors/test_no_lookahead.py`

禁止修改 `core/zg_indicators.py`、`core/zg_screen.py`、Q0 契约和其他工作包。

## 因子协议

`base.py`：

```python
@dataclass(frozen=True)
class FactorDefinition:
    name: str
    version: str
    required_columns: tuple[str, ...]
    lookback: int
    output_columns: tuple[str, ...]
    compute: Callable[[pd.DataFrame, Mapping[str, object]], pd.DataFrame]

def factor_signature(definition: FactorDefinition, params: Mapping[str, object], data_version: str) -> str:
    """SHA-256(name, version, canonical params, data version)."""
```

输入必须按 `ts_code,trade_date` 排序；计算以单股票组进行；输出必须保留 Q0 `FACTOR_INDEX_COLUMNS` 且行数不变。回看不足输出 NA，不输出 False。

单个 `definition.compute` 返回未加前缀的声明输出列；`FactorRegistry.compute` 对输出统一加上 `<factor_name>.` 前缀，例如 `zg.b1.v1.compat_hit_4_of_5`，索引列不加前缀。这样不同因子可以安全合并到同一宽表。

最小回看窗口固定为：公共因子取各自 rolling 窗口，B1 v1 为 114，砖型图 v1 为 114，双上五 v1 为 6。Registry 对每只股票的窗口不足行统一输出 NA。

`registry.py` 提供：

```python
class FactorRegistry:
    def register(self, definition: FactorDefinition) -> None: ...
    def resolve(self, name: str, version: str) -> FactorDefinition: ...
    def compute(self, name: str, version: str, bars: pd.DataFrame,
                params: Mapping[str, object] | None = None) -> pd.DataFrame: ...
```

重复注册同名同版本、未知因子和输出列不匹配均抛 `ContractError`。

## 公式要求

### 公共因子

- MA5/20/60/114 使用 `continuous_close`。
- volume_ma5/10/30 使用 `volume_shares`。
- `volume_ratio_ma5 = volume_shares / volume_ma5`。
- `daily_return_pct = continuous_close.pct_change() * 100`。
- 上穿条件为今日严格大于、昨日小于等于。

### B1 v1

复用 `core.zg_indicators.white_line`、`yellow_line`、`calc_kdj` 作为公式函数，不修改旧文件。输出设计规格第 7.3 节的全部列。近 5 日倍量使用 `volume / rolling(30).mean()`，阈值 2.4；兼容命中为 5 项至少 4 项。

### 砖型图 v1

复用 `core.zg_indicators.calc_brick`；价格位置使用黄线。输出设计规格第 7.4 节全部列。基础信号为绿转红且价在黄线上，强信号再要求 `strength > 2/3`。

### 双上五 v1

只包含：最近 5 日上穿 MA5、当前高于 MA5、当前量大于 MA5 量。禁止加入市值、MA20/60、换手率或涨停条件。

## 评分函数

`scoring.py` 实现以下确定性函数，全部返回 0-100：

```python
def capped_volume_score(ratio: float) -> float:
    return clamp((ratio - 1.0) / 1.5, 0.0, 1.0) * 100.0

def moderate_return_score(pct: float) -> float:
    if -1.0 <= pct <= 3.0:
        return 100.0
    if -3.0 < pct < -1.0:
        return (pct + 3.0) / 2.0 * 100.0
    if 3.0 < pct < 9.5:
        return (9.5 - pct) / 6.5 * 100.0
    return 0.0
```

B1 内部权重 30/25/20/15/10；砖型图 30/30/20/10/10；双上五 30/35/20/15。三主项组合权重均为 `1/3`。布尔项为真得 100、假得 0；连续项在测试中固定边界和封顶行为。

## TDD 任务

### 任务 1：基础协议和注册

- [ ] 先写 `test_registry.py`：注册、解析、重复拒绝、未知版本拒绝、签名参数顺序无关。
- [ ] 同一测试断言 Registry 输出列自动加因子名前缀，且索引列保持 `ts_code,trade_date`。
- [ ] 运行测试确认失败。
- [ ] 实现 `base.py` 和 `registry.py`。
- [ ] 运行测试确认通过。

### 任务 2：公共因子

- [ ] 先写 `test_common.py`：两个股票分别 rolling；不跨股票污染；前四日 MA5 为 NA；上穿边界正确。
- [ ] 运行测试确认失败。
- [ ] 实现 `common.py`。
- [ ] 运行测试确认通过。

### 任务 3：B1

- [ ] 在 `test_b1.py` 构造五项全真、逐项破坏和 4/5 样本；断言输出列、passed_count、兼容命中和 0-100 分数。
- [ ] 运行测试确认失败。
- [ ] 实现 `zg_b1.py`，不得自行加载行情。
- [ ] 运行测试确认通过。

### 任务 4：砖型图

- [ ] 在 `test_brick.py` 使用固定 OHLC 黄金序列，对比 `calc_brick` 的 brick_value、颜色切换、连续计数和 strength；覆盖弱红、强红、红转绿。
- [ ] 运行测试确认失败。
- [ ] 实现 `zg_brick.py`。
- [ ] 运行测试确认通过。

### 任务 5：双上五

- [ ] 在 `test_double_up_five.py` 覆盖今日上穿、5 日内上穿后保持、超过 5 日、当前跌回 MA5、量等于 MA5、量严格大于 MA5；断言结果不依赖市值和换手率列。
- [ ] 运行测试确认失败。
- [ ] 实现 `double_up_five.py`。
- [ ] 运行测试确认通过。

### 任务 6：评分和防前视

- [ ] 在 `test_scoring.py` 固定量比 1/1.75/2.5/4 和涨幅 -3/-1/0/3/6.25/9.5 的精确分数。
- [ ] 在 `test_no_lookahead.py` 对每个因子比较完整数据 t 日结果与截断到 t 的结果。
- [ ] 运行测试确认失败。
- [ ] 实现 `scoring.py`、三主项分数和组合分数。
- [ ] 运行 `pytest tests/quant/factors -q`，确认通过。
- [ ] 运行 `git diff --check`。
- [ ] 只提交本卡文件：`git commit -m "feat: 建立版本化量化因子平台"`。

## 验收

- 所有因子纯计算、逐股票隔离、截断不变。
- 双上五没有市值和旧规则回流。
- 量比评分封顶，当日大涨评分下降。
- 公式参数、版本和输出列均显式声明。
