# B1 v2 入场过滤实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 新增带缩量小阳线和最近 10 日无 S1 过滤的 B1 v2，并统一选股与新回测口径。

**架构：** 保留 `zg.b1` v1，新增同名 `2.0.0` 因子版本。实时选股复用相同公式，新策略显式引用 v2，避免旧因子缓存和研究快照被静默改写。

**技术栈：** Python、pandas、pytest、版本化因子注册中心。

---

### 任务 1：B1 v2 因子

**文件：**
- 创建：`core/quant/factors/zg_b1_v2.py`
- 修改：`core/quant/factors/__init__.py`
- 测试：`tests/quant/factors/test_zg_b1_v2.py`

- [ ] **步骤 1：编写失败测试**

验证 `entry_hit` 仅在原四项、小阳实体不超过 3%、当日缩量、前 10 日无 S1 时成立；验证最近第 10 日 S1 阻断、第 11 日 S1 不阻断。

- [ ] **步骤 2：运行测试验证失败**

运行：`.venv/Scripts/python.exe -m pytest tests/quant/factors/test_zg_b1_v2.py -q`

预期：因子版本尚未注册或输出列不存在。

- [ ] **步骤 3：实现最少代码**

注册 `FactorDefinition(name="zg.b1", version="2.0.0")`，输出 `small_positive_candle`、`volume_contracts`、`s1_signal`、`no_s1_previous_10` 和 `entry_hit`，窗口严格使用历史数据。

- [ ] **步骤 4：运行因子测试**

运行：`.venv/Scripts/python.exe -m pytest tests/quant/factors -q`

预期：全部通过。

### 任务 2：统一选股与策略引用

**文件：**
- 修改：`core/zg_screen.py`
- 修改：`core/quant/research/matrix.py`
- 修改：`config/quant/strategies/zg_b1_only_v2.json`
- 修改：`config/quant/strategies/zg_combo_v2.json`
- 测试：`tests/test_research_zg.py`
- 测试：`tests/quant/research/test_matrix.py`
- 测试：`tests/quant/strategy/test_loader.py`

- [ ] **步骤 1：编写失败测试**

验证实时 B1 在缺少缩量小阳线或最近 10 日存在 S1 时不命中，并验证矩阵和 v2 配置引用 `zg.b1.v2.entry_hit`。

- [ ] **步骤 2：运行测试验证失败**

运行：`.venv/Scripts/python.exe -m pytest tests/test_research_zg.py tests/quant/research/test_matrix.py tests/quant/strategy/test_loader.py -q`

预期：旧 B1 与矩阵仍使用 v1 口径。

- [ ] **步骤 3：实现最少代码**

让 `screen_B1` 返回七项严格检查；矩阵和新策略显式引用 v2 的 `entry_hit`，旧 v1 文件不修改。

- [ ] **步骤 4：运行相关与全量测试**

运行：`.venv/Scripts/python.exe -m pytest -q`

预期：全部通过。

### 任务 3：验证与提交

**文件：**
- 修改：本计划复选框

- [ ] **步骤 1：运行前端测试和构建**

运行：`npm test -- --run`、`npm run build`（工作目录 `web`）。

- [ ] **步骤 2：检查差异与敏感信息**

运行：`git diff --check`，确认不包含本地数据、缓存或密钥。

- [ ] **步骤 3：提交并推送**

运行：`git add -A && git commit -m "feat: 增加B1缩量小阳过滤" && git push origin main`。

