# 选股卡片与详情弹窗实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 把选股结果升级为真实指标驱动的预览卡片和完整详情弹窗。

**架构：** 新建纯 Python 指标呈现器，把参考脚本的 12 维度逻辑转换为可测试 JSON；API 提供批量预览；React 将卡片、弹窗与页面编排拆分，详情图表继续复用现有组件。

**技术栈：** FastAPI、SQLite、pandas、React 18、Vitest、lightweight-charts

---

### 任务 1：指标预览模型

**文件：**
- 创建：`core/screen_detail.py`
- 创建：`tests/test_screen_detail.py`

- [ ] **步骤 1：编写失败测试**

```python
def test_build_screen_detail_exposes_real_signal_metrics(sample_frame):
    detail = build_screen_detail("600000", sample_frame)
    assert len(detail["dimensions"]) == 12
    assert detail["metrics"]["close"] == sample_frame.iloc[-1]["close"]
    assert 0 <= detail["quality_score"] <= 100
```

- [ ] **步骤 2：运行测试确认缺少模块而失败**

运行：`.venv/Scripts/python.exe -m pytest tests/test_screen_detail.py -q`

- [ ] **步骤 3：实现最小纯函数**

复用 `white_line`、`yellow_line`、`calc_kdj`、`calc_macd`、`calc_brick`，输出 `metrics`、`dimensions`、`quality_score`、`status`、`summary` 和表格行。

- [ ] **步骤 4：运行测试确认通过**

运行：`.venv/Scripts/python.exe -m pytest tests/test_screen_detail.py -q`

### 任务 2：批量预览 API

**文件：**
- 修改：`api/main.py`
- 创建：`tests/test_screen_api.py`

- [ ] **步骤 1：编写失败测试**

```python
def test_screen_previews_rejects_more_than_twenty_codes(client):
    response = client.post("/api/screen/previews", json={"codes": [f"{i:06d}" for i in range(21)]})
    assert response.status_code == 422
```

- [ ] **步骤 2：运行测试验证端点尚不存在**

运行：`.venv/Scripts/python.exe -m pytest tests/test_screen_api.py -q`

- [ ] **步骤 3：实现批量接口并补充筛选基础字段**

接口规范：`POST /api/screen/previews` 接收一至二十个六位代码，返回 `{code: detail}`；每只股票独立捕获数据错误。`/api/screen` 增加 `total_mv`、`pct_chg`、`turnover`。

- [ ] **步骤 4：运行 API 测试确认通过**

运行：`.venv/Scripts/python.exe -m pytest tests/test_screen_api.py tests/test_research_api.py -q`

### 任务 3：卡片与弹窗组件

**文件：**
- 创建：`web/src/components/screen/StockSignalCard.jsx`
- 创建：`web/src/components/screen/StockSignalModal.jsx`
- 创建：`web/src/components/screen/screen.css`
- 创建：`web/src/components/screen/__tests__/StockSignalCard.test.jsx`
- 修改：`web/src/pages/Screen.jsx`

- [ ] **步骤 1：编写失败的卡片组件测试**

```jsx
render(<StockSignalCard stock={stock} detail={detail} rank={1} onOpen={() => {}} />)
expect(screen.getByText('综合质量')).toBeInTheDocument()
expect(screen.getByRole('button', { name: /查看.*详情/ })).toBeInTheDocument()
```

- [ ] **步骤 2：运行测试确认组件不存在而失败**

运行：`npm test -- --run src/components/screen/__tests__/StockSignalCard.test.jsx`

- [ ] **步骤 3：实现组件并接入页面**

卡片显示排名、状态、标签、摘要、四项指标和星级；弹窗显示关键价位、K 线、砖型图、信号表、位置表和 12 维度。页面只负责筛选、分页、预览缓存和打开/关闭状态。

- [ ] **步骤 4：运行前端测试和构建**

运行：`npm test`

运行：`npm run build`

### 任务 4：端到端校验

**文件：**
- 修改：`docs/superpowers/plans/2026-08-10-stock-screen-card-detail.md`

- [ ] **步骤 1：运行完整后端测试**

运行：`.venv/Scripts/python.exe -m pytest -q`

- [ ] **步骤 2：启动本地应用并验证选股页**

验证：筛选返回卡片；翻页只加载当前页预览；点击卡片打开详情；Esc、关闭按钮和遮罩关闭有效；桌面与手机宽度无横向溢出。

- [ ] **步骤 3：将本计划中的复选框更新为完成状态**

只有在相应验证命令成功后才勾选。
