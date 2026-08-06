# Web 前端架构说明

## 技术栈

- React 18 + Vite 5，入口为 `src/main.jsx`，页面与组件按模块拆分。
- Lightweight Charts 显示 K 线、成交量、MACD/KDJ 以及后端权威 Z 哥黄白线。
- Vitest + jsdom + Testing Library 覆盖纯格式化和 AI 研报关键交互。
- 全局 token 位于 `src/styles/global.css`；个股分析样式位于 `src/components/research/research.css`。

## 个股分析页面

```text
pages/Research.jsx
├── KlineChart.jsx                  现有 K 线 + 权威黄白线
├── research/BrickChart.jsx         后端砖型序列
└── research/AiResearchReport.jsx   三周期关键结论
    ├── TradePlan.jsx               买卖点、依据、触发、仓位和失效条件
    └── ReportDetails.jsx           默认收起的六类详细研报
```

页面在宽屏采用图表/建议分屏，1180px 以下纵向排列；375、768、1024、1440px 不应出现页面横向滚动。交互需有 hover 和 `:focus-visible` 状态，动态分析进度通过 `aria-live` 播报，减少动态偏好下关闭非必要动画。

## 数据流

1. 搜索股票后并行读取 K 线、基本面、Z 哥 bundle 和当前有效研报。
2. 开始 AI 分析后调用 `POST /api/research/ai/{code}/start`。
3. 每秒查询 job，最长 180 秒；complete 后读取 current，blocked/failed 显示可重试错误。
4. 切换股票、重新分析或卸载组件会取消旧轮询。

`apiFetch` 用于允许空结果的普通读取；`apiRequest` 用于任务链，HTTP 失败时抛错。前端不得自行计算 Z 哥指标、绕过质量门槛或拼装投资结论。

## 开发命令

```powershell
npm.cmd install --include=dev
npm.cmd run dev -- --port 3000
npm.cmd test
npm.cmd run build
```
