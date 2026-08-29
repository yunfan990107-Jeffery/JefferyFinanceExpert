# 中美关键经济数据影响展示实现计划

> **面向 AI 代理的工作者：** 在当前会话内按 TDD 逐步执行。

**目标：** 在信息总览页按中国和美国展示关键经济数据，并显示对股市的方向性影响。

**架构：** 后端宏观分析报告提供结构化影响解释；前端按 `country + metric` 关联经济数据与影响。旧报告使用无方向降级状态。

**技术栈：** Python、pytest、React 18、Vitest、CSS。

---

### 任务 1：扩展宏观报告契约

**文件：**
- 修改：`tests/test_intelligence_service.py`
- 修改：`core/intelligence_service.py`

- [ ] 编写失败测试，断言发送给 AI 的 schema 包含 `economic_data_impacts`。
- [ ] 运行测试，确认因字段缺失而失败。
- [ ] 最小修改宏观提示词和 required schema。
- [ ] 运行测试确认通过。

### 任务 2：实现中美分栏与影响颜色

**文件：**
- 修改：`web/src/pages/__tests__/News.test.jsx`
- 修改：`web/src/pages/News.jsx`
- 修改：`web/src/pages/news.css`

- [ ] 编写失败测试，断言中国/美国分组、前值和正负面标签。
- [ ] 运行测试，确认现有扁平列表无法满足断言。
- [ ] 实现数据分组、影响关联和降级文案。
- [ ] 添加红/绿/灰样式和响应式布局。
- [ ] 运行前端测试确认通过。

### 任务 3：回归验证

- [ ] 运行宏观/情报后端针对性测试。
- [ ] 运行前端全量测试和生产构建。
- [ ] 运行后端全量测试并如实记录既有失败。

### 任务 4：下一次公布日期

**文件：**
- 修改：`tests/test_macro_intelligence.py`
- 修改：`core/macro_intelligence.py`
- 修改：`web/src/pages/__tests__/News.test.jsx`
- 修改：`web/src/pages/News.jsx`
- 修改：`web/src/pages/news.css`

- [ ] 在标准化测试中加入多条未来日程，断言选择最近且无实际值的一条。
- [ ] 在信息总览测试中断言“下次公布”日期及缺失降级文案。
- [ ] 运行测试确认因字段和文案缺失而失败。
- [ ] 最小实现 `next_release_date` 提取和卡片展示。
- [ ] 通过 `macro_info_ws` 并发查询未来 45 天日历，匹配 `next_release_at` 北京时间。
- [ ] 运行针对性测试、前端全量测试与构建。
