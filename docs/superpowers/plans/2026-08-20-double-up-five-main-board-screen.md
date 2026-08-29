# 双上五与主板股票池实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:executing-plans 在当前会话逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。用户明确禁止使用 subagent。

**目标：** 新增严格 AND 的“双上五”策略，并让全部选股结果只包含非 ST 的沪深主板股票。

**架构：** 策略计算继续注册在 `core.zg_screen.SCREENERS`，行情规范化层保留涨跌幅和换手率字段。股票池资格由一个纯函数统一定义，同步预计算和 API 公共出口共同调用，前端移除分散的板块判断并增加新策略入口。

**技术栈：** Python、pandas、SQLite、FastAPI、React、pytest、Vitest。

---

## 文件职责

- `core/zg_screen.py`：主板资格纯函数、双上五计算及策略注册。
- `core/research_zg.py`：保留可选行情字段并声明双上五周期。
- `scripts/sync_daily.py`：仅为合格主板股票预计算全部信号。
- `api/main.py`：所有选股结果统一执行主板与 ST 过滤。
- `web/src/pages/Screen.jsx`：增加双上五选项，删除不完整的前端市场过滤。
- `tests/test_zg_screen.py`：双上五规则与主板资格单元测试。
- `tests/test_research_zg.py`：可选行情列保留和策略注册回归测试。
- `tests/test_screen_api.py`：选股接口股票池集成测试。
- `web/src/pages/__tests__/Screen.test.jsx`：双上五入口测试。

### 任务 1：锁定策略和股票池规则

- [ ] **步骤 1：编写失败的核心测试**

在 `tests/test_zg_screen.py` 创建主板代码、ST 排除、双上五全条件命中，以及分别破坏 5 日突破、10 日涨停、换手率和中期均线条件的测试。测试直接调用：

```python
from core.zg_screen import is_main_board_stock, screen_DoubleUpFive

assert is_main_board_stock("600000", "浦发银行") is True
assert is_main_board_stock("300001", "特锐德") is False
assert is_main_board_stock("600000", "ST浦发") is False
assert screen_DoubleUpFive("600000", qualifying_frame)["hit"] is True
```

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_zg_screen.py -q`

预期：FAIL，提示无法导入尚未实现的主板资格函数或双上五筛选器。

- [ ] **步骤 3：实现最小核心逻辑**

在 `core/zg_screen.py` 中增加：

```python
MAIN_BOARD_PREFIXES = ("600", "601", "603", "605", "000", "001", "002", "003")

def is_main_board_stock(code: str, name: str = "") -> bool:
    normalized = str(code).lower().removeprefix("sh").removeprefix("sz")
    return len(normalized) == 6 and normalized.isdigit() and normalized.startswith(MAIN_BOARD_PREFIXES) and "ST" not in str(name).upper()
```

实现 `screen_DoubleUpFive`：65 行门槛、最近 5 日 MA5 上穿且当前仍在其上、量大于 MA5、`close > MA20 > MA60`、MA20/MA60 五日向上、近 10 日涨幅不低于 9.8%、量大于 MA10、换手率大于 5% 且大于五日均值；全部为真才命中。注册名为“`双上五`”。

- [ ] **步骤 4：运行核心测试验证通过**

运行：`pytest tests/test_zg_screen.py -q`

预期：PASS。

### 任务 2：贯通行情字段与研究适配层

- [ ] **步骤 1：编写失败的适配层测试**

更新 `tests/test_research_zg.py`，断言 `prepare_zg_frame` 保留有效 `pct_chg` 和 `turnover`，并断言 `SCREENER_HORIZONS["双上五"] == "short"`、生产策略集合包含双上五。

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_research_zg.py -q`

预期：FAIL，显示可选列被丢弃或缺少新策略周期。

- [ ] **步骤 3：实现字段保留**

修改 `core/research_zg.py`，对 `amount` 沿用原有降级行为；对存在的 `pct_chg`、`turnover` 转为有限浮点数并保留。无效可选列不进入规范化结果，使双上五明确返回数据缺失而不是误报。

修改 `core/zg_screen._load_klines`，数据库存在时加载 `amount`、`pct_chg`、`turnover`。

- [ ] **步骤 4：运行适配层测试验证通过**

运行：`pytest tests/test_research_zg.py -q`

预期：PASS。

### 任务 3：全局执行主板股票池

- [ ] **步骤 1：编写失败的 API 测试**

在 `tests/test_screen_api.py` 使用临时 SQLite 数据替换 `api.main._market_db`，插入同一命中规则下的沪深主板、创业板、科创板、北交所与 ST 样本，调用 `/api/screen` 后断言只返回合格主板。

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_screen_api.py -q`

预期：FAIL，现有接口仍可能返回 ST 或非标准主板前缀。

- [ ] **步骤 3：实现公共过滤**

修改 `api/main.py` 使用模块级 `_market_db` 打开数据库，并在合并结果前调用 `is_main_board_stock(code, name)`。修改 `scripts/sync_daily.py`，从 `stock_list` 建立标准化名称映射，只对 `is_main_board_stock` 为真的代码预计算信号。

- [ ] **步骤 4：运行 API 测试验证通过**

运行：`pytest tests/test_screen_api.py -q`

预期：PASS。

### 任务 4：增加前端策略入口

- [ ] **步骤 1：编写失败的页面测试**

创建 `web/src/pages/__tests__/Screen.test.jsx`，mock `apiFetch` 和详情组件，渲染页面后断言存在可选规则“`双上五`”。

- [ ] **步骤 2：运行测试验证失败**

在 `web` 目录运行：`npm test -- --run src/pages/__tests__/Screen.test.jsx`

预期：FAIL，页面没有双上五入口。

- [ ] **步骤 3：实现入口并收敛过滤**

在 `web/src/pages/Screen.jsx` 的 `RULES` 增加“`双上五`”；删除只排除部分代码前缀的前端过滤，直接使用后端已经统一过滤的响应，再应用行业筛选。

- [ ] **步骤 4：运行页面测试验证通过**

在 `web` 目录运行：`npm test -- --run src/pages/__tests__/Screen.test.jsx`

预期：PASS。

### 任务 5：完整验证

- [ ] **步骤 1：运行后端相关测试**

运行：`pytest tests/test_zg_screen.py tests/test_research_zg.py tests/test_screen_api.py tests/test_screen_detail.py -q`

预期：全部 PASS。

- [ ] **步骤 2：运行前端测试和生产构建**

在 `web` 目录运行：`npm test -- --run src/pages/__tests__/Screen.test.jsx && npm run build`

预期：测试通过，Vite 生产构建成功。

- [ ] **步骤 3：检查变更边界**

运行：`git diff --check`，并只审阅本计划列出的文件，确保没有覆盖工作区内其他既有改动。由于相关文件在开始前已有未提交修改，本次不提交这些文件，避免把用户原有改动混入功能提交。
