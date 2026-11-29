# 研究资产目录：查询与复用说明

日期：2026-10-21。第一版已完成。目标是让后续策略找到已有数据、知道能否用、按需读取，不再靠猜文件名或重复扫描大文件。

**本期是零搬迁的逻辑规整，不是新建一个已经认证的全市场因子仓库。** 原有缓存、冻结输入与历史证据未删除、移动、改写；现有策略和前端调用链未变。

## 1. 从哪里开始

在项目根目录运行：

```powershell
# 当前目录：人可读，包含全部资产ID和原路径
Get-Content data/research_assets/catalog.md

# 查看可识别的既有因子输出
.venv/Scripts/python.exe -B -m core.research_assets list --kind factor_output

# 查看某个已验证的双上五资产身份、列和范围
.venv/Scripts/python.exe -B -m core.research_assets inspect b8fefdfaf16eaf8fcb5cd5f7
```

`data/research_assets/latest.json` 指向当前不可变目录；完整元数据在 `catalog-<catalog_id>.json`，不在 Git 中。代码、测试和本说明可进入 Git，原始数据与大缓存仍走独立备份。CLI 报错退出码为 2，不把未知资产或损坏目录当空结果。

## 2. 已整理的范围

当前目录覆盖 `data/quant/factor_cache/` 与 `data/quant/research_cache/`，共 **356 个文件、11,011,372,597 字节（约 11.01 GB）**。

| 类型 | 数量 | 允许用途 |
|---|---:|---|
| `factor_output` | 47 | 既有股票日因子结果，显式确认样本限制后可投影读取 |
| `selected_sample_features` | 1 | D42：事后成交股票集合，只作已有股票观察/复盘 |
| `quote_snapshot` | 24 | D54：实验抽样行情，只作受限观察 |
| `legacy_mixed` | 11 | D6：混合未来标签、标签驱动样本；禁止特征读取 |
| `research_summary` | 22 | 覆盖率/汇总，不是逐股票日特征 |
| `protected_input` | 17 | 当前复现/模拟所需输入，只查元数据，不由新入口导出 |
| `research_panel` | 231 | 其他旧研究面板，样本和字段角色尚未审核，只查元数据 |
| `metadata` | 1 | 实验身份说明，不作因子输入 |
| `unknown` | 2 | 旧 B1 版本/字段与当前注册声明不完全一致，禁止直接复用 |

每个文件记录完整 SHA256、原路径、逻辑大小、schema、行数、可取得的日期统计、读取权限和限制。日期统计不是完整股票/交易日覆盖证明。

另识别出 **15 组字节级相同内容，冗余逻辑长度约 221.27 MB**。仅登记、不合并、不删除；有些副本可能承载不同引用，不能把该数字视为已经可释放的磁盘空间。

两份未放行 B1 缓存：

- 旧 B1 v1 缓存缺少当前声明中的 `strict_hit_4_of_4` 列。
- 旧 B1 v3.0.0 缓存不能解析为当前已注册的精确版本。

这不等于文件损坏或应该删除；只是不能以当前声明保证其含义。

## 3. Python 读取示例

```python
from pathlib import Path
from core.research_assets.reader import AssetCatalog

assets = AssetCatalog(Path.cwd())
candidates = [
    row for row in assets.list(kind='factor_output')
    if row['factor']['name'] == 'price_volume.double_up_five'
    and row['factor']['version'] == '1.0.0'
]
asset = max(candidates, key=lambda row: row['rows'])

frame = assets.features(
    asset['asset_id'],
    columns=['hit', 'volume_ratio_ma5', 'score_0_100'],
    start='2026-07-01',
    end='2026-07-10',
    codes=['600000.SH'],
    acknowledge_partial=True,
)
print(frame)
print(frame.attrs)
```

该示例已用本地真实缓存验证，返回 8 行、5 列：`ts_code`、`trade_date` 加指定的 3 个字段。

注意：

- 字段、股票和起止日期都必须显式给出；不默认读取全部字段或全市场。
- 原始缓存中的参数、完整股票集合和原始计算起点没有全部恢复，所以 `original_parameters_verified` 与 `full_universe_certified` 都是 false。
- `acknowledge_partial=True` 不是“安全认证”，是调用者明确承认只在已有股票日上观察。**不得把返回行的出现/缺失、股票列表或内连接后的集合当新策略事前股票池。**
- 空结果只说明该资产没有请求的行，不等于当日全市场没有信号。
- 相同版本下可能有多个不同参数/区间缓存；本例按最大行数选择，只用于演示读取，不代表它就是生产默认参数或最权威版本。
- 内容变化会报 drift，应重建目录并审阅来源，而不是跳过 hash。

投影读取只解码所需列和日期/股票范围；但每次读取前仍会完整核对源文件 SHA256，因此不是零 I/O 或毫秒缓存命中。批量取一段数据复用，不要逐股票/逐字段反复读取同一大文件。

## 4. 特征与标签如何隔离

普通特征入口 `features()` 不允许读取 D6 混合面板，即使只请求 `return_5` 等历史字段。原因是其股票日集合本身来自收益标签与 purge，删掉未来列不能修复选样。

旧标签另有 `legacy_labels()`，仅接受 `purpose='legacy_evaluation'`，例如复核旧研究中某股票当年的记录。它只允许登记的结果列，不能把历史特征一并带出。返回的 `label_maturity_verified=False`，**不得把它直接用作新模型的时点训练标签**；仍需独立核实实际退出日期、标签成熟和样本选择。

D42 的 MA5/MA20、波动等字段本身是历史计算，但股票集合从旧研究的成交记录选择，不能据此评估新策略全市场胜率。D54 行情同样是实验抽样，不是通用市场底库。

其他 `research_panel` 暂不自动放行。没有做完审核比错把它当成安全特征更可取；后续按实验来源逐项增加明确适配器和测试，不仅凭列名猜测“没有未来”。

## 5. 怎样刷新目录

新增缓存、数据更新或来源变化后，在没有相关写入任务时运行：

```powershell
.venv/Scripts/python.exe -B -m core.research_assets index
```

命令只读上述两个缓存根，逐文件做 SHA256 和 parquet 元数据检查；只在 `data/research_assets/` 写少量目录资料。未访问 DuckDB、Tushare、新闻或 LLM，不计算因子、不回测、不清理旧文件。

同内容目录复用已有不可变文件；新内容产生新 catalog ID，`latest.json` 原子切换。目录 JSON 的自校验用于发现意外修改，不是外部签名或原始数据真实性背书。人工改目录权限不会绕过读取时的来源分类检查。

扫描或读取期间源文件发生可检测变化，会中止。当前没有与外部数据同步共用的锁调度，因此仍应避免同时刷新缓存和建立索引。损坏 parquet 会登记为 `invalid` 并阻止读取，不删除文件。

## 6. 后续策略如何使用

1. 先查目录，找已有函数/字段与对应版本，减少重复开发。
2. 若只研究指定股票在已有时段的指标，可使用受限投影，不把覆盖缺失变成筛选条件。
3. 若要评估全市场可交易策略，仍从当时可见的原始股票池构建标准特征面板；可复用原因子函数，但不能直接拿 D6/D42 的样本集合。
4. 新特征与未来标签物理分表；声明股票池、输入快照、参数、预热、发布日期/完成周期、计算版本和缺失语义后，才可讨论升级为通用数据集。
5. 新策略的成交/退出政策变化时，应重新定义可执行收益标签，不直接继承旧 H20 或旧止损结果。

本期没有重建全市场共享特征、没有创建新模型标签、没有将所有 231 个旧面板认证为可复用。这个边界是避免上一轮隐性选样问题复发的必要约束，不是声称“建好目录就完成因子挖掘”。

## 7. 代码与测试

- `core/research_assets/catalog.py`：内容身份、schema、分类、重复组和目录发布。
- `core/research_assets/reader.py`：字段白名单、样本确认、日期/股票过滤、源漂移与重复股票日检查。
- `core/research_assets/__main__.py`：index / list / inspect。
- `tests/research_assets/test_assets.py`：合成临时数据；不改生产库。
- `data/research_assets/verification.json`：本轮真实读取及保护输入核验摘要。

运行新测试：

```powershell
.venv/Scripts/python.exe -B -m pytest tests/research_assets --import-mode=importlib -p no:cacheprovider -q
```

新层不位于 `core/quant/` 冻结依赖内；没有为规整缓存而更新旧 hash。后续改动冻结量化代码仍须另行版本化和验证。

### 本轮验收结果

- 新增 22 项测试通过；连同既有因子、策略和平台相关测试共 **283 passed、1 deselected**。唯一主动排除的是导入完整 `api.main` 的全站挂载测试，避免本轮触发全局业务初始化，不将它冒称通过。
- 回归中仍有 4,985 条既有 pandas 弃用警告；本期未修改冻结代码处理这些警告。
- 对目录中的全部 356 个源文件再次计算 SHA256，均与索引一致；两个活跃候选输入与各自原 manifest 一致。
- 203 个冻结运行文件、252 个 D56 封存产物继续通过 hash 校验。
- 真实受限读取返回 8 行；D6 特征投影正确拒绝；没有打开原始数据库、回测或创建订单。

相关回归命令：

```powershell
.venv/Scripts/python.exe -B -m pytest tests/research_assets tests/quant/factors tests/quant/strategy tests/strategy_platform --import-mode=importlib -p no:cacheprovider -q -k 'not main_mounts' --disable-warnings
```
