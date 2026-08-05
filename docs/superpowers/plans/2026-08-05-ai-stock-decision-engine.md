# AI 个股分析决策引擎实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 将现有个股分析整合为可测试的模块化决策引擎，复用 K 线并增加黄白线、砖型图，同时生成短中长期、带依据和仓位的结构化 AI 研报。

**架构：** 使用不可变数据快照和严格质量门槛，确定性计算 Z 哥指标，并行运行技术面、基本面、行业宏观、新闻事件分析器，再通过多周期综合、反方和风险审查生成通用与个人化建议。FastAPI 只管理任务和报告接口，React 页面按 V3 原型呈现关键结果并按需展开详细研报。

**技术栈：** Python 3.13、FastAPI、Pydantic、pandas、SQLite、OpenAI 兼容 LLM、React 18、Vite 5、Lightweight Charts、Vitest、Testing Library。

**设计规格：** `docs/superpowers/specs/2026-08-05-ai-stock-decision-engine-design.md`

---

## 实施前状态与约束

- 当前工作区已有未提交修改，尤其是 `api/main.py`、`web/src/pages/Research.jsx` 和未跟踪的 `core/agents.py` 等。不得 reset、checkout 或覆盖这些内容。
- `web/src/pages/Dashboard.jsx`、`web/src/pages/Portfolio.jsx` 和 `scripts/sync_daily.py` 的改动与本计划无关，任何任务都不得 stage 它们。
- 当前完整测试基线为 43 passed、7 skipped、7 failed；7 个失败来自旧的 portfolio attribution 接口缺失。本计划不得增加失败数，相关修复单独处理。
- 每个任务提交前必须执行 `git diff --check`，并仅 stage 该任务列出的文件。
- 开始实施时在当前工作区创建 `codex/ai-stock-decision-engine` 分支，让已有未提交修改随工作区保留：

```powershell
git switch -c codex/ai-stock-decision-engine
git status --short
```

## 文件结构

### 后端新增文件

- `core/research_models.py`：Pydantic 领域模型和严格报告契约。
- `core/research_snapshot.py`：统一数据快照、来源时间和质量门槛。
- `core/research_zg.py`：Z 哥指标的序列与信号结构化适配。
- `core/research_analyzers.py`：四路专业分析器和异步 LLM 调用。
- `core/research_decision.py`：动态权重、风险否决、交易动作校验和综合决策。
- `core/research_store.py`：SQLite 报告、任务、有效期和失效状态存储。
- `core/research_service.py`：完整分析流程编排和任务状态。

### 后端修改文件

- `core/llm_client.py`：增加异步适配器，不改变现有同步入口。
- `core/config.py`：默认 DeepSeek V4 Flash、thinking 配置和安全默认值。
- `api/main.py`：删除在接口函数中的研究业务逻辑，增加薄任务/报告端点和 Z 哥序列端点。
- `.env.example`：记录无密钥的 DeepSeek V4 Flash 配置模板。
- `requirements.txt`：显式声明 Pydantic 2 运行时版本。
- `requirements-dev.txt`：声明 pytest、pytest-asyncio 和 HTTP 测试依赖。

### 前端新增文件

- `web/src/components/research/AiResearchReport.jsx`：V3 AI 研报主组件。
- `web/src/components/research/TradePlan.jsx`：买卖点和个人化动作。
- `web/src/components/research/ReportDetails.jsx`：详细技术面、基本面、新闻和风险折叠区。
- `web/src/components/research/BrickChart.jsx`：砖型图轻量展示。
- `web/src/components/research/research.css`：字体、排版、间距、响应式和状态样式。
- `web/src/components/research/reportFormat.js`：前端纯格式化和状态映射函数。
- `web/src/components/research/__tests__/AiResearchReport.test.jsx`：研报呈现测试。
- `web/src/components/research/__tests__/reportFormat.test.js`：纯格式化测试。
- `web/src/test/setup.js`：Vitest DOM 测试初始化。

### 前端修改文件

- `web/src/components/KlineChart.jsx`：接收权威黄白线序列，不再用 MA10/MA30 近似。
- `web/src/pages/Research.jsx`：两大部分布局、分析任务轮询和报告状态。
- `web/src/api.js`：保留通用 `apiFetch`，新增抛错型 `apiRequest` 供长任务使用。
- `web/package.json`、`web/package-lock.json`、`web/vite.config.js`：增加 Vitest 测试配置。

### 测试新增文件

- `tests/test_research_models.py`
- `tests/test_research_snapshot.py`
- `tests/test_research_zg.py`
- `tests/test_research_analyzers.py`
- `tests/test_research_decision.py`
- `tests/test_research_store.py`
- `tests/test_research_service.py`
- `tests/test_research_api.py`
- `tests/research_report_samples.py`：跨测试复用的严格报告工厂。
- `tests/research_snapshot_samples.py`：跨测试复用的数据快照工厂。

---

### 任务 1：建立严格的研究报告领域模型

**文件：**
- 创建：`core/research_models.py`
- 创建：`tests/test_research_models.py`
- 创建：`tests/research_report_samples.py`
- 创建：`requirements-dev.txt`
- 修改：`requirements.txt`

- [ ] **步骤 1：编写失败的价格区间和交易动作测试**

```python
import pytest
from pydantic import ValidationError
from core.research_models import Evidence, InvalidationRule, PriceRange, TradeAction


def test_price_range_rejects_reversed_bounds():
    with pytest.raises(ValidationError):
        PriceRange(low=102, high=98)


def test_trade_action_requires_reason_and_invalidation():
    with pytest.raises(ValidationError):
        TradeAction(
            action="initial_buy",
            price_range=PriceRange(low=98, high=102),
            triggers=["缩量企稳"],
            position_delta_pct=10,
            reasons=[],
        invalidation_conditions=[],
            confidence=0.76,
            horizon="medium",
            scope="general",
        )


def test_valid_trade_action_is_serializable():
    action = TradeAction(
        action="initial_buy",
        price_range=PriceRange(low=98, high=102),
        triggers=["缩量企稳"],
        position_delta_pct=10,
        reasons=[Evidence(kind="technical", summary="黄线支撑", source="daily_k", as_of="2026-08-04")],
        invalidation_conditions=[InvalidationRule(kind="price_below", description="收盘连续两日低于 94", threshold=94)],
        confidence=0.76,
        horizon="medium",
        scope="general",
    )
    assert action.model_dump()["price_range"] == {"low": 98.0, "high": 102.0}
```

- [ ] **步骤 2：运行测试确认模型尚不存在**

运行：

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
.\.venv\Scripts\python.exe -m pytest tests\test_research_models.py -q -p no:cacheprovider
```

预期：FAIL，报错 `ModuleNotFoundError: No module named 'core.research_models'`。

- [ ] **步骤 3：实现最小领域模型**

在 `core/research_models.py` 定义并保持以下公开名称一致：

```python
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Horizon = Literal["short", "medium", "long"]
ActionType = Literal["initial_buy", "add", "reduce", "take_profit", "stop_loss", "exit"]
AdviceScope = Literal["general", "personalized"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceStamp(StrictModel):
    name: str
    as_of: str
    fetched_at: datetime
    url: str = ""


class Evidence(StrictModel):
    kind: Literal["technical", "fundamental", "valuation", "industry_macro", "news_event", "portfolio", "risk"]
    summary: str = Field(min_length=1)
    source: str = Field(min_length=1)
    as_of: str = Field(min_length=1)
    url: str = ""


class PriceRange(StrictModel):
    low: float = Field(gt=0)
    high: float = Field(gt=0)

    @model_validator(mode="after")
    def bounds_are_ordered(self):
        if self.low > self.high:
            raise ValueError("price range low must be <= high")
        return self


class InvalidationRule(StrictModel):
    kind: Literal["price_below", "price_above", "new_financials", "major_event", "zg_reversal", "portfolio_limit", "manual"]
    description: str = Field(min_length=1)
    threshold: float | None = None


class TradeAction(StrictModel):
    action: ActionType
    price_range: PriceRange
    triggers: list[str] = Field(min_length=1)
    position_delta_pct: float = Field(ge=-100, le=100)
    reasons: list[Evidence] = Field(min_length=1)
    invalidation_conditions: list[InvalidationRule] = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)
    horizon: Horizon
    scope: AdviceScope


class QualityGate(StrictModel):
    passed: bool
    score: int = Field(ge=0, le=100)
    missing_items: list[str] = Field(default_factory=list)
    stale_items: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    blocked_horizons: list[Horizon] = Field(default_factory=list)


class ZgSignal(StrictModel):
    name: str
    version: str
    hit: bool
    strength: float
    horizon: Horizon
    values: dict[str, object]
    trigger_rule: str
    invalidation_condition: str
    as_of: str


class AnalyzerResult(StrictModel):
    dimension: Literal["technical", "fundamental", "industry_macro", "news_event"]
    score: int = Field(ge=0, le=100)
    summary: str
    evidence: list[Evidence]
    risks: list[str]
    details: str
    failed: bool = False
    error: str = ""


class HorizonDecision(StrictModel):
    horizon: Horizon
    one_sentence_advice: str
    confidence: float = Field(ge=0, le=1)
    general_trade_plan: list[TradeAction]
    personalized_trade_plan: list[TradeAction]
    fundamental_overview: str
    external_news_impact: str
    key_reasons: list[Evidence]
    main_risks: list[str]
    invalidation_conditions: list[InvalidationRule]


class ReportDetails(StrictModel):
    technical: str
    fundamental: str
    industry_macro: str
    news_events: str
    devil_advocate: str
    risk_review: str


class ResearchReport(StrictModel):
    report_id: str
    code: str
    name: str
    generated_at: datetime
    data_as_of: str
    financial_as_of: str
    snapshot_hash: str
    status: Literal["valid", "blocked", "expired", "invalidated"]
    quality_gate: QualityGate
    z_ge_signals: list[ZgSignal]
    horizons: dict[Horizon, HorizonDecision]
    details: ReportDetails
    sources: list[SourceStamp]
    expires_at: dict[Horizon, datetime]
    invalidation_reason: str = ""


class ResearchJob(StrictModel):
    job_id: str
    code: str
    status: Literal["queued", "running", "blocked", "complete", "failed"]
    stage: Literal["snapshot", "quality_gate", "z_ge", "analyzers", "decision", "persist", "complete"]
    progress: int = Field(ge=0, le=100)
    report_id: str = ""
    error: str = ""
    created_at: datetime
    updated_at: datetime
```

在 `tests/research_report_samples.py` 增加完整、可复用的报告工厂：

```python
from datetime import datetime, timedelta, timezone

from core.research_models import (
    Evidence, HorizonDecision, InvalidationRule, PriceRange, QualityGate, ReportDetails,
    ResearchReport, SourceStamp, TradeAction,
)


def make_evidence(kind="technical"):
    return Evidence(kind=kind, summary="测试证据", source="fixture", as_of="2026-08-04")


def make_action(horizon="medium", scope="general", delta=10):
    return TradeAction(
        action="initial_buy" if delta > 0 else "reduce",
        price_range=PriceRange(low=98, high=102),
        triggers=["测试触发条件"],
        position_delta_pct=delta,
        reasons=[make_evidence()],
        invalidation_conditions=[InvalidationRule(kind="price_below", description="测试失效条件", threshold=94)],
        confidence=0.76,
        horizon=horizon,
        scope=scope,
    )


def make_decision(horizon):
    return HorizonDecision(
        horizon=horizon,
        one_sentence_advice="等待条件确认后分批执行。",
        confidence=0.76,
        general_trade_plan=[make_action(horizon=horizon)],
        personalized_trade_plan=[make_action(horizon=horizon, scope="personalized")],
        fundamental_overview="基本面概览",
        external_news_impact="外部环境概览",
        key_reasons=[make_evidence()],
        main_risks=["测试风险"],
        invalidation_conditions=[InvalidationRule(kind="price_below", description="测试失效条件", threshold=94)],
    )


def make_report():
    now = datetime(2026, 8, 5, tzinfo=timezone.utc)
    return ResearchReport(
        report_id="R1",
        code="600000",
        name="示例股份",
        generated_at=now,
        data_as_of="2026-08-04",
        financial_as_of="2026-06-30",
        snapshot_hash="snapshot-v1",
        status="valid",
        quality_gate=QualityGate(passed=True, score=100),
        z_ge_signals=[],
        horizons={h: make_decision(h) for h in ("short", "medium", "long")},
        details=ReportDetails(
            technical="技术面详细分析", fundamental="基本面详细分析",
            industry_macro="行业宏观详细分析", news_events="新闻事件详细分析",
            devil_advocate="反方观点", risk_review="风险审查",
        ),
        sources=[SourceStamp(name="fixture", as_of="2026-08-04", fetched_at=now)],
        expires_at={"short": now + timedelta(days=1), "medium": now + timedelta(days=7), "long": now + timedelta(days=30)},
    )
```

`requirements.txt` 增加 `pydantic>=2.6`；`requirements-dev.txt` 内容固定为：

```text
pytest>=8.0
pytest-asyncio>=0.23
httpx>=0.27
```

- [ ] **步骤 4：运行模型测试确认通过**

运行上一条 pytest 命令。预期：3 passed。

- [ ] **步骤 5：提交领域模型**

```powershell
git add core\research_models.py tests\test_research_models.py tests\research_report_samples.py requirements.txt requirements-dev.txt
git diff --cached --check
git commit -m "feat: add stock research report models"
```

---

### 任务 2：构建统一数据快照与质量门槛

**文件：**
- 创建：`core/research_snapshot.py`
- 创建：`tests/test_research_snapshot.py`
- 创建：`tests/research_snapshot_samples.py`
- 修改：`core/data_fetcher.py`
- 修改：`tests/test_data_fetcher.py`

- [ ] **步骤 1：编写质量门槛失败与分周期阻断测试**

```python
from datetime import datetime, timezone
from core.research_snapshot import ResearchSnapshot, evaluate_quality


def make_snapshot(**overrides):
    base = dict(
        code="600000",
        name="示例股份",
        price={"price": 100.0, "as_of": "2026-08-04"},
        kline=[{"date": f"2026-01-{(i % 28) + 1:02d}", "open": 10, "high": 11, "low": 9, "close": 10, "volume": 1000} for i in range(120)],
        fundamentals={"periods": [{"period": f"Q{i}", "roe": 10 + i} for i in range(8)], "as_of": "2026-06-30"},
        valuation={"pe": 15, "pb": 2},
        industry_macro={"industry": "银行"},
        news_events=[],
        portfolio={"position_pct": 15, "cost": 105},
        risk_profile="balanced",
        sources=[],
        data_conflicts=[],
        captured_at=datetime.now(timezone.utc),
    )
    base.update(overrides)
    return ResearchSnapshot(**base)


def test_quality_blocks_all_advice_without_120_kline_rows():
    gate = evaluate_quality(make_snapshot(kline=[]))
    assert gate.passed is False
    assert set(gate.blocked_horizons) == {"short", "medium", "long"}


def test_quality_only_blocks_long_horizon_without_financial_history():
    snapshot = make_snapshot(fundamentals={"periods": [{"period": "2026Q2", "roe": 12}], "as_of": "2026-06-30"})
    gate = evaluate_quality(snapshot)
    assert gate.passed is True
    assert gate.blocked_horizons == ["long"]
```

测试通过后把同一个 `make_snapshot()` 函数移动到 `tests/research_snapshot_samples.py`，`test_research_snapshot.py` 改为：

```python
from core.research_snapshot import evaluate_quality
from research_snapshot_samples import make_snapshot
```

后续测试统一从该工厂导入，不再定义隐式 fixture。

- [ ] **步骤 2：运行测试确认失败**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_research_snapshot.py -q -p no:cacheprovider
```

预期：FAIL，模块不存在。

- [ ] **步骤 3：实现快照模型、项目数据提供器和质量门槛**

`core/research_snapshot.py` 必须提供：

```python
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sqlite3

from pydantic import BaseModel, ConfigDict

from core import data_fetcher, portfolio
from core.research_models import QualityGate, SourceStamp


class ResearchSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str
    name: str
    price: dict
    kline: list[dict]
    fundamentals: dict
    valuation: dict
    industry_macro: dict
    news_events: list[dict]
    portfolio: dict
    risk_profile: str
    sources: list[SourceStamp]
    data_conflicts: list[str]
    captured_at: datetime


def evaluate_quality(snapshot: ResearchSnapshot) -> QualityGate:
    missing: list[str] = []
    blocked: list[str] = []
    if not snapshot.code or not snapshot.name:
        missing.append("stock_identity")
    if snapshot.price.get("price") is None or not snapshot.price.get("as_of"):
        missing.append("latest_price")
    if len(snapshot.kline) < 120:
        missing.append("kline_120")
    periods = snapshot.fundamentals.get("periods", [])
    if not snapshot.fundamentals.get("as_of"):
        missing.append("fundamentals_as_of")
    conflicts = list(snapshot.data_conflicts)
    if missing or conflicts:
        blocked.extend(["short", "medium", "long"])
    elif len(periods) < 8:
        blocked.append("long")
    score = max(0, 100 - len(missing) * 25 - (10 if "long" in blocked and not missing else 0))
    return QualityGate(
        passed=not missing and not conflicts,
        score=max(0, score - len(conflicts) * 20),
        missing_items=missing,
        conflicts=conflicts,
        blocked_horizons=blocked,
    )


SOURCE_PRIORITY = {
    "exchange_disclosure": 100,
    "company_report": 95,
    "regulator": 95,
    "structured_market_data": 90,
    "mainstream_financial_media": 60,
    "other_media": 30,
}


class ProjectDataProvider:
    def __init__(self, db_path: Path):
        self.db_path = db_path

    def load_identity(self, code: str) -> dict:
        raw = code.removeprefix("sh").removeprefix("sz").removeprefix("bj")
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute("SELECT name FROM stock_list WHERE REPLACE(REPLACE(REPLACE(code,'sh',''),'sz',''),'bj','')=?", (raw,)).fetchone()
        return {"code": raw, "name": row[0] if row else raw}

    def load_kline(self, code: str) -> list[dict]:
        return data_fetcher.get_kline(code, days=500)

    def load_fundamentals(self, code: str) -> dict:
        return data_fetcher.get_financial_history(code, periods=12)

    def load_portfolio(self, code: str) -> dict:
        positions = portfolio.get_portfolio().get("positions", [])
        return next((p for p in positions if p.get("code") == code), {})

    async def build_snapshot(self, code: str, risk_profile: str) -> ResearchSnapshot:
        import asyncio
        identity, kline, fundamentals, holding = await asyncio.gather(
            asyncio.to_thread(self.load_identity, code),
            asyncio.to_thread(self.load_kline, code),
            asyncio.to_thread(self.load_fundamentals, code),
            asyncio.to_thread(self.load_portfolio, code),
        )
        price = {"price": kline[-1]["close"] if kline else None, "as_of": kline[-1]["date"] if kline else ""}
        return ResearchSnapshot(
            code=identity["code"], name=identity["name"], price=price, kline=kline,
            fundamentals=fundamentals, valuation={}, industry_macro={}, news_events=[],
            portfolio=holding, risk_profile=risk_profile, sources=[], data_conflicts=[], captured_at=datetime.now().astimezone(),
        )
```

在 `core/data_fetcher.py` 新增 `get_financial_history(code, periods=12)`，复用 `ak.stock_financial_indicators_ths(symbol=code)`，将最近 `periods` 行转换为：

```python
{
    "as_of": "2026-06-30",
    "periods": [
        {"period": "2026-06-30", "roe": "12.1", "net_margin": "8.2", "debt_ratio": "41.0", "revenue": "...", "net_profit": "..."}
    ],
}
```

提供器为每个事实记录来源类别；同一事实冲突时只允许更高优先级来源覆盖低优先级来源。相同优先级仍冲突时，把字段名和两个来源写入 `data_conflicts`，由质量门槛阻断明确建议。

报告期依次尝试 `报告期`、`报告日期`、`日期` 和 DataFrame index；全部缺失时返回空 `as_of`，让质量门槛阻断，而不是填入当前日期。`tests/test_data_fetcher.py` 使用假的 DataFrame 验证行序、最近 12 期截断和缺少报告期时不伪造日期。

`build_snapshot()` 在同一函数内调用提供器，给每个数据块记录 `SourceStamp`；网络新闻和宏观数据在任务 4 接入后填充，现阶段返回空数组而不是伪造内容。

- [ ] **步骤 4：运行快照测试确认通过**

运行上一条 pytest 命令。预期：2 passed。

- [ ] **步骤 5：提交数据快照**

```powershell
git add core\research_snapshot.py core\data_fetcher.py tests\test_research_snapshot.py tests\research_snapshot_samples.py tests\test_data_fetcher.py
git diff --cached --check
git commit -m "feat: add research snapshot quality gate"
```

---

### 任务 3：结构化 Z 哥指标与图表序列

**文件：**
- 创建：`core/research_zg.py`
- 创建：`tests/test_research_zg.py`
- 修改：`api/main.py:552-578`

- [ ] **步骤 1：编写黄白线、砖型图和信号结构测试**

```python
import pandas as pd
from core.research_zg import build_zg_bundle


def sample_frame(rows=140):
    return pd.DataFrame({
        "date": pd.date_range("2026-01-01", periods=rows).strftime("%Y-%m-%d"),
        "open": [10 + i * 0.02 for i in range(rows)],
        "high": [10.5 + i * 0.02 for i in range(rows)],
        "low": [9.5 + i * 0.02 for i in range(rows)],
        "close": [10.2 + i * 0.02 for i in range(rows)],
        "volume": [1000 + i for i in range(rows)],
        "amount": [10000 + i * 10 for i in range(rows)],
    })


def test_zg_bundle_keeps_series_aligned():
    result = build_zg_bundle("600000", sample_frame())
    assert len(result["chart"]["white_line"]) == 140
    assert len(result["chart"]["yellow_line"]) == 140
    assert len(result["chart"]["brick"]) == 140
    assert result["chart"]["white_line"][-1]["time"] == result["chart"]["brick"][-1]["time"]


def test_zg_bundle_exposes_canonical_brick_fields():
    result = build_zg_bundle("600000", sample_frame())
    latest = result["chart"]["brick"][-1]
    assert set(latest) == {"time", "value", "is_red", "green_to_red", "red_to_green", "strength"}
    assert all({"name", "hit", "values", "as_of"} <= set(signal) for signal in result["signals"])
```

- [ ] **步骤 2：运行测试确认失败**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_research_zg.py -q -p no:cacheprovider
```

预期：FAIL，模块不存在。

- [ ] **步骤 3：实现权威序列适配器**

`core/research_zg.py` 的核心实现：

```python
from __future__ import annotations

import pandas as pd

import logging

from core.zg_indicators import (
    calc_brick, white_line, yellow_line, brick_signal,
    deep_v_signal, oamv_status, trend_status,
)
from core.zg_screen import SCREENERS

log = logging.getLogger(__name__)

SCREENER_HORIZONS = {
    "B1": "short", "红砖": "short", "B1宽松": "short",
    "周线B1": "medium", "B2": "short", "Tepu": "medium", "单针": "short",
}


def _point(time: str, value: float) -> dict:
    return {"time": time, "value": round(float(value), 4)}


def run_screeners(code: str) -> dict[str, dict]:
    results = {}
    for name, screener in SCREENERS.items():
        try:
            results[name] = screener(code)
        except Exception as exc:
            log.exception("Z哥筛选器失败: %s", name)
            results[name] = {"hit": False, "score": 0, "details": "计算失败", "error": str(exc)}
    return results


def build_zg_bundle(code: str, df: pd.DataFrame, screener_results: dict[str, dict] | None = None) -> dict:
    dates = df["date"].astype(str).tolist()
    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    white = white_line(close)
    yellow = yellow_line(close)
    brick = calc_brick(high, low, close)
    latest_brick = brick_signal(high, low, close, float(yellow.iloc[-1]))
    brick_points = [
        {
            "time": dates[i],
            "value": round(float(row.brick_val), 4),
            "is_red": bool(row.is_red),
            "green_to_red": bool(row.green_to_red),
            "red_to_green": bool(row.red_to_green),
            "strength": round(float(row.strength), 4),
        }
        for i, row in enumerate(brick.itertuples())
    ]
    signals = [{
        "name": "brick",
        "version": "zg-2026-08",
        "hit": bool(latest_brick["signal"]),
        "strength": float(latest_brick["strength"]),
        "horizon": "short",
        "values": latest_brick,
        "trigger_rule": "绿转红且收盘位于黄线上方",
        "invalidation_condition": "红转绿或收盘跌破黄线",
        "as_of": dates[-1],
    }]
    deep_v = deep_v_signal(high, low, close)
    oamv = oamv_status(df["amount"].astype(float), close)
    trend = trend_status(close)
    signals.extend([
        {
            "name": "deep_v", "version": "zg-2026-08", "hit": bool(deep_v.get("signals")),
            "strength": float(len(deep_v.get("signals", []))), "horizon": "short", "values": deep_v,
            "trigger_rule": "深V结构满足既定参数", "invalidation_condition": "结构低点被有效跌破", "as_of": dates[-1],
        },
        {
            "name": "oamv", "version": "zg-2026-08", "hit": oamv.get("status") == "HEALTHY",
            "strength": float(oamv.get("cap", 0)), "horizon": "short", "values": oamv,
            "trigger_rule": "OAMV资金状态转强", "invalidation_condition": "OAMV状态转弱", "as_of": dates[-1],
        },
        {
            "name": "trend", "version": "zg-2026-08", "hit": bool(trend.get("daily_bull")),
            "strength": 1.0 if trend.get("daily_bull") else 0.0, "horizon": "medium", "values": trend,
            "trigger_rule": "日线趋势满足多头条件", "invalidation_condition": "趋势状态反转", "as_of": dates[-1],
        },
    ])
    for name, result in (screener_results or {}).items():
        signals.append({
            "name": name, "version": "zg-2026-08", "hit": bool(result.get("hit")),
            "strength": float(result.get("score", 0)), "horizon": SCREENER_HORIZONS[name],
            "values": result, "trigger_rule": result.get("details", ""),
            "invalidation_condition": "对应筛选规则不再满足", "as_of": dates[-1],
        })
    return {
        "code": code,
        "as_of": dates[-1],
        "chart": {
            "white_line": [_point(dates[i], value) for i, value in enumerate(white)],
            "yellow_line": [_point(dates[i], value) for i, value in enumerate(yellow)],
            "brick": brick_points,
        },
        "signals": signals,
    }
```

API 和研究服务先调用 `run_screeners(code)`，再把结果传入 `build_zg_bundle()`；单元测试只传固定 DataFrame，不访问真实数据库。

- [ ] **步骤 4：将现有 `/api/zg/{code}` 改为调用适配器并保留旧快照字段**

端点读取一次 K 线 DataFrame，返回：

```python
bundle = build_zg_bundle(raw_code, df)
return {"data": bundle}
```

删除端点内重复的指标拼装逻辑。前端在任务 8 才切换，因此此任务提交前手动请求一次并检查 `chart.white_line`、`chart.yellow_line`、`chart.brick`。

- [ ] **步骤 5：运行测试并提交**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_research_zg.py -q -p no:cacheprovider
git add core\research_zg.py tests\test_research_zg.py api\main.py
git diff --cached --check
git commit -m "feat: expose canonical Z Ge indicator series"
```

预期：2 passed。

---

### 任务 4：修复异步 LLM 调用并实现四路分析器

**文件：**
- 修改：`core/llm_client.py:34-72`
- 修改：`core/config.py:30-41`
- 修改：`.env.example`
- 创建：`core/research_analyzers.py`
- 创建：`tests/test_research_analyzers.py`

- [ ] **步骤 1：编写异步适配器和真正并行测试**

```python
import asyncio
import time
import pytest

from core.research_analyzers import run_analyzers
from research_snapshot_samples import make_snapshot


@pytest.mark.asyncio
async def test_analyzers_run_concurrently(monkeypatch):
    async def fake_chat(system_prompt, user_prompt, max_tokens=800):
        await asyncio.sleep(0.05)
        dimension = system_prompt.split(":")[-1]
        return '{"dimension":"%s","score":70,"summary":"ok","evidence":[],"risks":[],"details":"detail","failed":false,"error":""}' % dimension

    monkeypatch.setattr("core.research_analyzers.achat", fake_chat)
    started = time.perf_counter()
    results = await run_analyzers(make_snapshot(), [])
    elapsed = time.perf_counter() - started
    assert len(results) == 4
    assert elapsed < 0.15


def test_default_deepseek_model(monkeypatch):
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    from core.config import Config
    config = Config()
    assert config.llm_model == "deepseek-v4-flash"
    assert config.llm_base_url == "https://api.deepseek.com"
    assert config.llm_thinking == "enabled"
```

- [ ] **步骤 2：运行测试确认失败**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_research_analyzers.py -q -p no:cacheprovider
```

预期：FAIL，`run_analyzers` 不存在。

- [ ] **步骤 3：为同步 LLM 客户端增加安全异步入口**

先把 `core/config.py` 的 LLM 默认配置改为：

```python
from dataclasses import field

llm_api_key: str = field(default_factory=lambda: os.getenv("LLM_API_KEY", ""))
llm_base_url: str = field(default_factory=lambda: os.getenv("LLM_BASE_URL", "https://api.deepseek.com"))
llm_model: str = field(default_factory=lambda: os.getenv("LLM_MODEL", "deepseek-v4-flash"))
llm_thinking: str = field(default_factory=lambda: os.getenv("LLM_THINKING", "enabled"))
```

`.env.example` 只保存无敏感信息的示例值：

```text
LLM_API_KEY=replace-with-local-secret
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-v4-flash
LLM_THINKING=enabled
```

不得把真实 key 写入测试、提交或命令输出。

在 `core/llm_client.py` 增加：

```python
import asyncio


async def achat(system_prompt: str, user_prompt: str, max_tokens: int = 800, *, json_mode: bool = False) -> str:
    return await asyncio.to_thread(
        chat, system_prompt, user_prompt, max_tokens,
        json_mode=json_mode, thinking=config.llm_thinking,
    )
```

将 `chat()` 扩展为兼容签名 `chat(system_prompt, user_prompt, max_tokens=800, *, json_mode=False, thinking=None)`。请求 payload 在 `thinking` 为 `enabled` 或 `disabled` 时增加：

```python
payload["thinking"] = {"type": thinking}
if json_mode:
    payload["response_format"] = {"type": "json_object"}
```

保留原有前三个位置参数和 `chat_with_tools()` 的现有入口，避免影响复盘和旧测试。分析器与综合器调用 `achat(..., json_mode=True)`，确保使用 DeepSeek V4 Flash JSON Output；Pydantic 仍负责最终契约校验。

- [ ] **步骤 4：实现四路分析器和严格解析**

`core/research_analyzers.py`：

```python
from __future__ import annotations

import asyncio
import json

from pydantic import ValidationError

from core.llm_client import achat
from core.research_models import AnalyzerResult, ZgSignal
from core.research_snapshot import ResearchSnapshot

DIMENSIONS = ("technical", "fundamental", "industry_macro", "news_event")


def _system_prompt(dimension: str) -> str:
    return f"你是A股研究分析器:{dimension}。只使用输入快照，输出严格JSON；事实必须引用来源，不直接生成最终买卖指令。"


def _user_prompt(snapshot: ResearchSnapshot, signals: list[ZgSignal], dimension: str) -> str:
    payload = {"dimension": dimension, "snapshot": snapshot.model_dump(mode="json"), "z_ge_signals": [s.model_dump(mode="json") for s in signals]}
    return json.dumps(payload, ensure_ascii=False)


async def _run_one(snapshot: ResearchSnapshot, signals: list[ZgSignal], dimension: str) -> AnalyzerResult:
    try:
        raw = await achat(_system_prompt(dimension), _user_prompt(snapshot, signals, dimension), max_tokens=1200, json_mode=True)
        return AnalyzerResult.model_validate_json(raw.strip().removeprefix("```json").removesuffix("```"))
    except (ValidationError, json.JSONDecodeError, ValueError) as exc:
        return AnalyzerResult(dimension=dimension, score=0, summary="分析器返回无效", evidence=[], risks=[], details="", failed=True, error=str(exc))


async def run_analyzers(snapshot: ResearchSnapshot, signals: list[ZgSignal]) -> list[AnalyzerResult]:
    return list(await asyncio.gather(*(_run_one(snapshot, signals, dimension) for dimension in DIMENSIONS)))
```

新闻抓取、宏观和事件读取在快照构建阶段使用 `asyncio.to_thread()` 并行完成；删除 `core/stock_news.py` 中 `await llm_chat(...)` 对同步函数的错误调用。情绪判断归入 `news_event` 分析器，数据获取层只返回事实。

- [ ] **步骤 5：运行分析器和既有 LLM 测试**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_research_analyzers.py tests\test_llm_client.py -q -p no:cacheprovider
```

预期：新测试和既有 LLM 测试全部通过。

- [ ] **步骤 6：提交异步分析器**

```powershell
git add core\config.py core\llm_client.py core\research_analyzers.py core\stock_news.py tests\test_research_analyzers.py .env.example
git diff --cached --check
git commit -m "feat: run stock research analyzers concurrently"
```

---

### 任务 5：实现多周期综合、交易动作校验和风险否决

**文件：**
- 创建：`core/research_decision.py`
- 创建：`tests/test_research_decision.py`

- [ ] **步骤 1：编写动态权重、阻断和个人仓位测试**

```python
from core.research_decision import DEFAULT_WEIGHTS, enforce_decision_rules
from research_report_samples import make_report


def test_dynamic_weights_sum_to_one():
    assert DEFAULT_WEIGHTS["short"]["technical"] == 0.40
    assert DEFAULT_WEIGHTS["long"]["fundamental"] == 0.40
    assert all(abs(sum(weights.values()) - 1) < 1e-9 for weights in DEFAULT_WEIGHTS.values())


def test_blocked_horizon_removes_trade_actions():
    report = make_report()
    report.quality_gate.blocked_horizons = ["long"]
    cleaned = enforce_decision_rules(report, max_position_pct=25)
    assert cleaned.horizons["long"].general_trade_plan == []
    assert "数据质量" in cleaned.horizons["long"].one_sentence_advice


def test_personalized_actions_do_not_exceed_position_limit():
    cleaned = enforce_decision_rules(make_report(), current_position_pct=20, max_position_pct=25)
    buys = [a for a in cleaned.horizons["medium"].personalized_trade_plan if a.position_delta_pct > 0]
    assert sum(a.position_delta_pct for a in buys) <= 5
```

- [ ] **步骤 2：运行测试确认失败**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_research_decision.py -q -p no:cacheprovider
```

预期：FAIL，模块不存在。

- [ ] **步骤 3：实现权重与确定性后置规则**

`core/research_decision.py` 必须定义：

```python
DEFAULT_WEIGHTS = {
    "short": {"technical": 0.40, "fundamental": 0.15, "valuation": 0.05, "industry_macro": 0.15, "news_event": 0.25},
    "medium": {"technical": 0.20, "fundamental": 0.30, "valuation": 0.20, "industry_macro": 0.15, "news_event": 0.15},
    "long": {"technical": 0.05, "fundamental": 0.40, "valuation": 0.20, "industry_macro": 0.25, "news_event": 0.10},
}


def enforce_decision_rules(report, current_position_pct=0.0, max_position_pct=25.0):
    for horizon in report.quality_gate.blocked_horizons:
        decision = report.horizons[horizon]
        decision.general_trade_plan = []
        decision.personalized_trade_plan = []
        decision.one_sentence_advice = "数据质量不足，暂停明确买卖建议。"
        decision.confidence = min(decision.confidence, 0.3)
    for decision in report.horizons.values():
        remaining = max(0.0, max_position_pct - current_position_pct)
        buys = [a for a in decision.personalized_trade_plan if a.position_delta_pct > 0]
        requested = sum(a.position_delta_pct for a in buys)
        scale = min(1.0, remaining / requested) if requested else 1.0
        for action in buys:
            action.position_delta_pct = round(action.position_delta_pct * scale, 2)
    return report
```

增加 `has_fatal_risk()`：重大财务造假、退市/监管、流动性不可交易或关键来源冲突时清空对应周期动作并写入风险理由。

- [ ] **步骤 4：实现严格综合器**

`async def synthesize_report(snapshot, gate, signals, analyzer_results) -> ResearchReport` 将快照、质量门槛、Z 哥信号、四路分析结果、旧版反方和风险角色提示词通过 `await achat(...)` 发送给 LLM，要求直接输出 `ResearchReport` JSON。解析只允许：

```python
report = ResearchReport.model_validate_json(clean_json_fence(raw))
return enforce_decision_rules(
    report,
    current_position_pct=float(snapshot.portfolio.get("position_pct", 0)),
    max_position_pct=risk_limit(snapshot.risk_profile),
)
```

解析失败抛出 `DecisionValidationError`，不得回退为“中性 + 原始文本”。

- [ ] **步骤 5：运行测试并提交**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_research_decision.py tests\test_research_models.py -q -p no:cacheprovider
git add core\research_decision.py tests\test_research_decision.py
git diff --cached --check
git commit -m "feat: add multi-horizon stock decision rules"
```

---

### 任务 6：持久化报告、任务和失效生命周期

**文件：**
- 创建：`core/research_store.py`
- 创建：`tests/test_research_store.py`

- [ ] **步骤 1：编写报告保存、当前版本和失效测试**

```python
from core.research_store import ResearchStore, evaluate_lifecycle
from research_report_samples import make_report


def test_store_returns_latest_valid_report(tmp_path):
    sample_report = make_report()
    store = ResearchStore(tmp_path / "research.sqlite")
    store.save_report(sample_report)
    loaded = store.get_current_report(sample_report.code)
    assert loaded.report_id == sample_report.report_id


def test_store_invalidates_report_with_reason(tmp_path):
    sample_report = make_report()
    store = ResearchStore(tmp_path / "research.sqlite")
    store.save_report(sample_report)
    store.invalidate(sample_report.report_id, "新财报发布")
    loaded = store.get_report(sample_report.report_id)
    assert loaded.status == "invalidated"
    assert loaded.invalidation_reason == "新财报发布"


def test_lifecycle_detects_structured_price_rule():
    report = make_report()
    status, reason = evaluate_lifecycle(
        report,
        current_price=93,
        latest_financial_as_of="2026-06-30",
        has_major_event=False,
        zg_reversed=False,
    )
    assert status == "invalidated"
    assert "测试失效条件" in reason
```

- [ ] **步骤 2：运行测试确认失败**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_research_store.py -q -p no:cacheprovider
```

- [ ] **步骤 3：实现 SQLite 存储**

`ResearchStore.init_tables()` 使用以下表，不修改现有行情或持仓表：

```sql
CREATE TABLE IF NOT EXISTS research_reports (
  report_id TEXT PRIMARY KEY,
  code TEXT NOT NULL,
  version INTEGER NOT NULL,
  generated_at TEXT NOT NULL,
  status TEXT NOT NULL,
  expires_short TEXT NOT NULL,
  expires_medium TEXT NOT NULL,
  expires_long TEXT NOT NULL,
  report_json TEXT NOT NULL,
  invalidation_reason TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_research_reports_code_version
ON research_reports(code, version DESC);

CREATE TABLE IF NOT EXISTS research_jobs (
  job_id TEXT PRIMARY KEY,
  code TEXT NOT NULL,
  status TEXT NOT NULL,
  stage TEXT NOT NULL,
  progress INTEGER NOT NULL,
  report_id TEXT DEFAULT '',
  error TEXT DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
```

报告 JSON 使用 `report.model_dump_json()`；读取使用 `ResearchReport.model_validate_json()`。所有连接使用上下文管理器和参数化 SQL。

同时实现 `evaluate_lifecycle()`：

```python
from datetime import datetime


def evaluate_lifecycle(report, current_price, latest_financial_as_of, has_major_event, zg_reversed):
    if has_major_event:
        return "invalidated", "发生重大事件"
    if latest_financial_as_of and latest_financial_as_of > report.financial_as_of:
        return "invalidated", "新财报发布"
    if zg_reversed:
        return "invalidated", "Z哥关键趋势信号反转"
    rules = [
        rule
        for decision in report.horizons.values()
        for action in decision.personalized_trade_plan + decision.general_trade_plan
        for rule in action.invalidation_conditions
    ]
    for rule in rules:
        if rule.kind == "price_below" and rule.threshold is not None and current_price < rule.threshold:
            return "invalidated", rule.description
        if rule.kind == "price_above" and rule.threshold is not None and current_price > rule.threshold:
            return "invalidated", rule.description
    if all(expires_at <= datetime.now(expires_at.tzinfo) for expires_at in report.expires_at.values()):
        return "expired", "所有周期建议均已过期"
    return report.status, report.invalidation_reason
```

`ResearchService.get_current_report(code)` 读取报告后获取轻量最新价、财报日期、重大事件标志和 Z 哥趋势状态，调用该函数；状态变化时立即写回 store。API 的 current 端点只能调用服务，不直接执行生命周期 SQL。

- [ ] **步骤 4：运行测试并提交**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_research_store.py -q -p no:cacheprovider
git add core\research_store.py tests\test_research_store.py
git diff --cached --check
git commit -m "feat: persist stock research report lifecycle"
```

---

### 任务 7：编排研究服务和任务状态

**文件：**
- 创建：`core/research_service.py`
- 创建：`tests/test_research_service.py`
- 修改：`core/stock_news.py`
- 修改：`core/stock_events.py`
- 修改：`core/macro.py`

- [ ] **步骤 1：编写阶段进度和质量门槛短路测试**

```python
import pytest
from dataclasses import dataclass

from core.research_service import ResearchService
from core.research_store import ResearchStore
from research_report_samples import make_report
from research_snapshot_samples import make_snapshot


@dataclass
class FakeProvider:
    kline: list

    async def build_snapshot(self, code, risk_profile):
        return make_snapshot(kline=self.kline, risk_profile=risk_profile)


async def async_fake_analyzers(snapshot, signals):
    return []


def async_fake_report(report):
    async def _fake(*args, **kwargs):
        return report.model_copy(deep=True)
    return _fake


@pytest.mark.asyncio
async def test_service_stops_before_llm_when_quality_fails(tmp_path, monkeypatch):
    fake_provider = FakeProvider(kline=[])
    store = ResearchStore(tmp_path / "research.sqlite")
    called = False

    async def forbidden(*args, **kwargs):
        nonlocal called
        called = True

    monkeypatch.setattr("core.research_service.run_analyzers", forbidden)
    service = ResearchService(fake_provider, store)
    job = await service.run("600000")
    assert called is False
    assert job.status == "blocked"
    assert store.get_job(job.job_id).stage == "quality_gate"


@pytest.mark.asyncio
async def test_service_records_stage_progress(tmp_path, monkeypatch):
    fake_provider = FakeProvider(kline=make_snapshot().kline)
    store = ResearchStore(tmp_path / "research.sqlite")
    valid_report = make_report()
    monkeypatch.setattr("core.research_service.run_analyzers", async_fake_analyzers)
    monkeypatch.setattr("core.research_service.synthesize_report", async_fake_report(valid_report))
    service = ResearchService(fake_provider, store)
    job = await service.run("600000")
    assert job.status == "complete"
    assert job.progress == 100


@pytest.mark.asyncio
async def test_service_blocks_when_multiple_analyzers_fail(tmp_path, monkeypatch):
    from core.research_models import AnalyzerResult

    fake_provider = FakeProvider(kline=make_snapshot().kline)
    store = ResearchStore(tmp_path / "research.sqlite")

    async def failed_analyzers(snapshot, signals):
        return [
            AnalyzerResult(dimension=dimension, score=0, summary="失败", evidence=[], risks=[], details="", failed=True, error="timeout")
            for dimension in ("technical", "fundamental")
        ]

    monkeypatch.setattr("core.research_service.run_analyzers", failed_analyzers)
    service = ResearchService(fake_provider, store)
    job = await service.run("600000")
    assert job.status == "blocked"
    assert "分析器" in job.error
```

- [ ] **步骤 2：运行测试确认失败**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_research_service.py -q -p no:cacheprovider
```

- [ ] **步骤 3：实现服务编排**

服务阶段固定为：

```python
STAGES = {
    "snapshot": 10,
    "quality_gate": 20,
    "z_ge": 35,
    "analyzers": 65,
    "decision": 85,
    "persist": 95,
    "complete": 100,
}
```

外部事实写入快照的方式固定为：

```python
news, events, macro = await asyncio.gather(
    asyncio.to_thread(search_news, snapshot.code, snapshot.name, 20),
    asyncio.to_thread(get_stock_events, snapshot.code),
    asyncio.to_thread(get_macro_snapshot),
)
snapshot = snapshot.model_copy(update={
    "news_events": [*news, *events],
    "industry_macro": macro,
})
```

因此 `search_news()`、`get_stock_events()` 和 `get_macro_snapshot()` 在本任务结束时都是同步事实函数；只有服务负责线程适配和并发。

`ResearchService.run(code, risk_profile="balanced")`：

1. 创建 job；
2. 并行构建行情/财务/持仓快照和新闻、宏观、事件事实，将外部事实写回同一个不可变快照；
3. 执行质量门槛；
4. 若所有周期均阻断，保存 blocked job 并返回；
5. 构建 Z 哥 bundle；
6. 并行运行分析器；
7. 技术面与基本面任一失败，或任意两个分析器失败时阻断明确建议；只有一个非关键分析器失败时继续并降低置信度；
8. 综合、校验和后置风险规则；
9. 设置短期 1 交易日、中期 7 日、长期 30 日有效期；
10. 保存报告并完成 job。

快照完成后使用以下稳定摘要传给综合器并保存到报告：

```python
import hashlib

snapshot_json = snapshot.model_dump_json(exclude={"captured_at"})
snapshot_hash = hashlib.sha256(snapshot_json.encode("utf-8")).hexdigest()
```

报告的 `data_as_of` 取最后一根 K 线日期，`financial_as_of` 取财务快照报告期，禁止由 LLM 自行填写这三个元数据字段；服务在模型解析后覆盖为确定性值。

所有异常在服务边界转成简短 job error 并写日志，API 不接收 traceback。

- [ ] **步骤 4：把网络数据函数改成事实获取层**

- `stock_news.search_news()` 不再调用 LLM，只返回标题、摘要、来源、URL 和时间。
- `stock_events.get_stock_events()` 返回结构化事件并用日志记录失败。
- `macro.get_macro_context()` 拆为 `get_macro_snapshot() -> dict`，保留兼容文本包装函数供旧调用者使用。
- 服务使用 `asyncio.gather(asyncio.to_thread(...))` 并行获取这些同步 AkShare 数据。

- [ ] **步骤 5：运行服务测试并提交**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_research_service.py tests\test_research_analyzers.py -q -p no:cacheprovider
git add core\research_service.py core\stock_news.py core\stock_events.py core\macro.py tests\test_research_service.py
git diff --cached --check
git commit -m "feat: orchestrate stock research jobs"
```

---

### 任务 8：将 FastAPI 改为薄任务与报告接口

**文件：**
- 修改：`api/main.py:200-405`
- 创建：`tests/test_research_api.py`

- [ ] **步骤 1：编写 API 合约测试**

```python
from fastapi.testclient import TestClient
from api.main import app

client = TestClient(app)


def test_start_research_returns_job(monkeypatch):
    monkeypatch.setattr("api.main.start_research_job", lambda code, risk_profile: {"job_id": "J1", "status": "queued"})
    response = client.post("/api/research/ai/600000/start", json={"risk_profile": "balanced"})
    assert response.status_code == 202
    assert response.json()["data"] == {"job_id": "J1", "status": "queued"}


def test_job_endpoint_does_not_return_traceback(monkeypatch):
    monkeypatch.setattr("api.main.research_store.get_job", lambda job_id: {"job_id": job_id, "status": "failed", "error": "分析失败"})
    response = client.get("/api/research/ai/jobs/J1")
    assert response.status_code == 200
    assert "traceback" not in response.text.lower()
```

- [ ] **步骤 2：运行测试确认失败**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_research_api.py -q -p no:cacheprovider
```

- [ ] **步骤 3：实现薄端点**

端点契约：

```text
POST /api/research/ai/{code}/start       -> 202 {job_id,status}
GET  /api/research/ai/jobs/{job_id}      -> {status,stage,progress,report_id,error}
GET  /api/research/ai/{code}/current     -> 当前有效 ResearchReport 或 404
GET  /api/research/ai/{code}/history     -> 报告版本摘要列表
GET  /api/zg/{code}                      -> Z 哥快照、黄白线与砖型序列
```

使用 `BackgroundTasks` 或应用级 executor 启动 `ResearchService.run()`；端点内不得包含 SQL、pandas 指标计算或 prompt 拼装。删除当前 `/api/research/ai/{code}` 的 140 行内联实现。旧 `/api/research/{code}` 暂时保留并标注 deprecated，前端切换完成后在任务 11 删除。

- [ ] **步骤 4：运行 API 与相关后端测试**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_research_api.py tests\test_research_service.py tests\test_research_zg.py -q -p no:cacheprovider
```

- [ ] **步骤 5：提交 API**

```powershell
git add api\main.py tests\test_research_api.py
git diff --cached --check
git commit -m "feat: add asynchronous stock research API"
```

---

### 任务 9：增加前端测试基础和研报格式化函数

**文件：**
- 修改：`web/package.json`
- 修改：`web/package-lock.json`
- 修改：`web/vite.config.js`
- 创建：`web/src/test/setup.js`
- 创建：`web/src/components/research/reportFormat.js`
- 创建：`web/src/components/research/__tests__/reportFormat.test.js`

- [ ] **步骤 1：安装测试依赖并增加脚本**

在 `web` 目录运行：

```powershell
npm install --save-dev vitest jsdom @testing-library/react @testing-library/jest-dom @testing-library/user-event
```

`package.json` 增加：

```json
"test": "vitest run"
```

`vite.config.js` 增加：

```javascript
test: {
  environment: 'jsdom',
  setupFiles: './src/test/setup.js',
}
```

`web/src/test/setup.js`：

```javascript
import '@testing-library/jest-dom/vitest';
```

- [ ] **步骤 2：编写失败的格式化测试**

```javascript
import { describe, expect, it } from 'vitest';
import { actionLabel, horizonLabel, reportCanAdvise } from '../reportFormat';

describe('report format', () => {
  it('maps action and horizon labels', () => {
    expect(actionLabel('initial_buy')).toBe('首次买入');
    expect(horizonLabel('medium')).toBe('中期 · 3–12 月');
  });

  it('blocks advice when quality fails', () => {
    expect(reportCanAdvise({ passed: false, blocked_horizons: ['short', 'medium', 'long'] }, 'medium')).toBe(false);
  });
});
```

- [ ] **步骤 3：运行测试确认失败**

```powershell
Set-Location web
npm test -- --run src/components/research/__tests__/reportFormat.test.js
```

预期：FAIL，格式化函数不存在。

- [ ] **步骤 4：实现纯格式化函数并确认通过**

```javascript
const ACTION_LABELS = {
  initial_buy: '首次买入', add: '加仓', reduce: '减仓',
  take_profit: '止盈', stop_loss: '止损', exit: '退出',
};

const HORIZON_LABELS = {
  short: '短期 · 1–4 周', medium: '中期 · 3–12 月', long: '长期 · 1–3 年',
};

export const actionLabel = action => ACTION_LABELS[action] || action;
export const horizonLabel = horizon => HORIZON_LABELS[horizon] || horizon;
export const reportCanAdvise = (gate, horizon) => gate?.passed === true && !gate.blocked_horizons?.includes(horizon);
```

运行上一条 npm test 命令。预期：2 passed。

- [ ] **步骤 5：提交前端测试基础**

```powershell
Set-Location ..
git add web\package.json web\package-lock.json web\vite.config.js web\src\test\setup.js web\src\components\research\reportFormat.js web\src\components\research\__tests__\reportFormat.test.js
git diff --cached --check
git commit -m "test: add research UI test foundation"
```

---

### 任务 10：在现有 K 线中显示权威黄白线和砖型图

**文件：**
- 修改：`web/src/components/KlineChart.jsx:1-160`
- 创建：`web/src/components/research/BrickChart.jsx`
- 修改：`web/src/pages/Research.jsx`

- [ ] **步骤 1：把 `KlineChart` 的 Z 哥接口固定为后端序列**

组件签名改为：

```javascript
export default function KlineChart({
  data,
  height = 700,
  subIndicator = 'macd',
  zgSeries = null,
  showZgLines = false,
})
```

删除 `maMode !== 'ma'` 分支中的 MA10/MA30 近似计算。`showZgLines && zgSeries` 时直接绘制：

```javascript
const white = mainChart.addLineSeries({ color: '#CBD5E1', lineWidth: 2, lastValueVisible: false, priceLineVisible: false });
white.setData(zgSeries.white_line);
const yellow = mainChart.addLineSeries({ color: '#F59E0B', lineWidth: 2, lastValueVisible: false, priceLineVisible: false });
yellow.setData(zgSeries.yellow_line);
```

- [ ] **步骤 2：实现砖型图组件**

`BrickChart.jsx` 接收 `data`，使用 SVG 或 Lightweight Charts histogram 呈现 `value`，红砖使用 `#DC2626`，绿砖使用 `#059669`，同时显示绿转红/红转绿文字标签。组件不得重新计算指标。

公开签名：

```javascript
export default function BrickChart({ data = [], height = 96 })
```

- [ ] **步骤 3：在 Research 页面获取 `/api/zg/{code}` 并加入开关**

基础研究请求改为并行获取 K 线、基本面和 Z 哥序列；按钮文字为“黄白线”和“砖型图”。默认显示黄白线，砖型图在 K 线下方显示并可关闭。

- [ ] **步骤 4：运行构建验证**

```powershell
Set-Location web
npm run build
```

预期：Vite build 成功，没有未定义变量或组件导入错误。

- [ ] **步骤 5：提交 K 线增强**

```powershell
Set-Location ..
git add web\src\components\KlineChart.jsx web\src\components\research\BrickChart.jsx web\src\pages\Research.jsx
git diff --cached --check
git commit -m "feat: show Z Ge lines and brick chart"
```

---

### 任务 11：实现 V3 AI 研报组件和任务轮询

**文件：**
- 创建：`web/src/components/research/AiResearchReport.jsx`
- 创建：`web/src/components/research/TradePlan.jsx`
- 创建：`web/src/components/research/ReportDetails.jsx`
- 创建：`web/src/components/research/research.css`
- 创建：`web/src/components/research/__tests__/AiResearchReport.test.jsx`
- 修改：`web/src/pages/Research.jsx`
- 修改：`web/src/api.js`

- [ ] **步骤 1：编写关键内容与详细研报折叠测试**

```javascript
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import AiResearchReport from '../AiResearchReport';

const action = {
  action: 'initial_buy',
  price_range: { low: 98, high: 102 },
  triggers: ['缩量企稳'],
  position_delta_pct: 10,
  reasons: [{ kind: 'technical', summary: '黄线支撑', source: 'daily_k', as_of: '2026-08-04' }],
  invalidation_conditions: [{ kind: 'price_below', description: '跌破 94', threshold: 94 }],
  confidence: 0.76,
  horizon: 'medium',
  scope: 'general',
};

const decision = {
  horizon: 'medium',
  one_sentence_advice: '等待回踩后分批买入。',
  confidence: 0.76,
  general_trade_plan: [action],
  personalized_trade_plan: [{ ...action, scope: 'personalized', position_delta_pct: 5 }],
  fundamental_overview: '公司基本面概览',
  external_news_impact: '外部环境与新闻影响',
  key_reasons: action.reasons,
  main_risks: ['需求风险'],
  invalidation_conditions: [{ kind: 'price_below', description: '跌破 94', threshold: 94 }],
};

const sampleReport = {
  report_id: 'R1', code: '600000', name: '示例股份',
  generated_at: '2026-08-05T22:30:00+08:00', data_as_of: '2026-08-04', financial_as_of: '2026-06-30', snapshot_hash: 'snapshot-v1', status: 'valid',
  quality_gate: { passed: true, score: 100, missing_items: [], stale_items: [], conflicts: [], blocked_horizons: [] },
  z_ge_signals: [],
  horizons: { short: { ...decision, horizon: 'short' }, medium: decision, long: { ...decision, horizon: 'long' } },
  details: {
    technical: '技术面详细分析', fundamental: '基本面详细分析', industry_macro: '行业宏观详细分析',
    news_events: '新闻面详细分析', devil_advocate: '反方观点', risk_review: '风险审查',
  },
  sources: [],
  expires_at: { short: '2026-08-06T22:30:00+08:00', medium: '2026-08-12T22:30:00+08:00', long: '2026-09-04T22:30:00+08:00' },
};

it('shows the required key report content', () => {
  render(<AiResearchReport report={sampleReport} />);
  expect(screen.getByText('一句话建议')).toBeInTheDocument();
  expect(screen.getByText('具体买卖点及依据')).toBeInTheDocument();
  expect(screen.getByText('公司基本面概览')).toBeInTheDocument();
  expect(screen.getByText('外部环境与新闻影响')).toBeInTheDocument();
});

it('reveals detailed reports on demand', async () => {
  render(<AiResearchReport report={sampleReport} />);
  expect(screen.queryByText('技术面详细分析')).not.toBeVisible();
  await userEvent.click(screen.getByRole('button', { name: '查看详细研报' }));
  expect(screen.getByText('技术面详细分析')).toBeVisible();
});
```

- [ ] **步骤 2：运行组件测试确认失败**

```powershell
Set-Location web
npm test -- --run src/components/research/__tests__/AiResearchReport.test.jsx
```

预期：FAIL，组件不存在。

- [ ] **步骤 3：实现 V3 研报组件**

`AiResearchReport` 默认 medium 周期，提供 short/medium/long 三个可键盘操作的 tab。默认只渲染：

- 一句话建议和置信度；
- `TradePlan` 的具体买卖点、依据和仓位；
- 个人化建议；
- 公司基本面概览；
- 外部环境与新闻影响；
- 数据质量、生成时间和有效期。

`ReportDetails` 默认收起，按钮点击后显示技术面、基本面、行业宏观、新闻事件、反方和风险详情。

- [ ] **步骤 4：实现符合 V3 的视觉样式**

`research.css` 必须使用现有 token；不得新增互相冲突的全局变量。落实：

- Fira Sans 用于标题和正文，Fira Code 用于价格、比例、指标和代码；
- 4/8 像素间距体系和 6–10 像素圆角；
- `#2563EB` 主色、`#DC2626` 红涨、`#059669` 绿跌、`#7C3AED` Z 哥强调；
- 买卖状态同时用文字和边框，不只依赖红绿；
- 所有按钮和 tab 有 `:hover`、`:focus-visible`；
- 375、768、1024、1440 像素无横向滚动；
- `prefers-reduced-motion` 下关闭非必要动画。

- [ ] **步骤 5：增加抛错型 API 与轮询**

`web/src/api.js` 增加：

```javascript
export async function apiRequest(path, options = {}) {
  const response = await fetch(path, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.error || response.statusText || '请求失败');
  return payload.data ?? payload;
}
```

`Research.jsx` 的 AI 流程：POST start → 每 1 秒 GET job → complete 后 GET current。组件卸载、切换股票或重新分析时清除 timer。轮询最长 180 秒，超时显示可重试错误。

- [ ] **步骤 6：运行组件测试与前端构建**

```powershell
npm test
npm run build
```

预期：所有 Vitest 测试通过，Vite build 成功。

- [ ] **步骤 7：提交 AI 研报 UI**

```powershell
Set-Location ..
git add web\src\components\research\AiResearchReport.jsx web\src\components\research\TradePlan.jsx web\src\components\research\ReportDetails.jsx web\src\components\research\research.css web\src\components\research\__tests__\AiResearchReport.test.jsx web\src\pages\Research.jsx web\src\api.js
git diff --cached --check
git commit -m "feat: add multi-horizon AI research report UI"
```

---

### 任务 12：迁移旧入口、更新文档并完成端到端验证

**文件：**
- 修改：`api/main.py`
- 删除：`core/agents.py`
- 删除：`core/stock_research.py`
- 删除：`tests/test_stock_research.py`
- 删除：`task_plan.md`
- 删除：`findings.md`
- 删除：`progress.md`
- 修改：`README.md`
- 修改：`docs/AI_CONTEXT.md`
- 修改：`web/ARCHITECTURE.md`
- 修改：`CHANGELOG.md`

- [ ] **步骤 1：确认新前端不再调用旧研究入口**

运行：

```powershell
rg -n '/api/research/\{code\}|/api/research/' web\src api tests
```

预期：`web/src` 只出现新的 `/api/research/ai/...` 任务和报告端点。

- [ ] **步骤 2：确认旧实现已被新链路完整覆盖**

先只读检查旧文件，不直接删除：

```powershell
rg -n 'stock_research|research_stock|STOCK_RESEARCH_PIPELINE|core\.agents|/api/research/\{code\}' api core tests web\src README.md docs
Get-Content -Raw core\agents.py
Get-Content -Raw task_plan.md
Get-Content -Raw findings.md
Get-Content -Raw progress.md
```

逐项确认：

- `research_analyzers.py` 和 `research_decision.py` 已接管 `core/agents.py` 的简易多 Agent 职责；
- `ResearchService`、新任务 API 和报告 API 已覆盖 `core/stock_research.py` 与旧 `/api/research/{code}`；
- 新的模型、服务和 API 测试已覆盖 `tests/test_stock_research.py` 中仍有价值的行为；
- 根目录三个临时规划文件的有效内容已经进入本规格、实现计划或正式架构文档；
- `agents/devil_advocate.md`、`agents/risk_control.md`、`agents/quality_review.md`、`agents/technical_analysis.md` 仍被新链路复用，不得删除；历史研究备忘录和归档任务文档不得删除。

任何待删除文件如果在实现期间出现未覆盖的新内容或新的用户修改，停止删除该文件并报告冲突，不得覆盖或强删。

- [ ] **步骤 3：删除旧 AI 分析入口、重复实现和已覆盖的临时文件**

在 `api/main.py` 删除旧 `research_stock` 导入和 `/api/research/{code}` 端点，只保留 `/api/research/ai/...` 新端点。使用 `apply_patch` 精确删除：

- `core/agents.py`；
- `core/stock_research.py`；
- `tests/test_stock_research.py`；
- 根目录 `task_plan.md`、`findings.md`、`progress.md`。

删除后运行：

```powershell
rg -n 'stock_research|research_stock|STOCK_RESEARCH_PIPELINE|core\.agents|/api/research/\{code\}' api core tests web\src
```

预期：产品代码和测试中无旧实现、旧导入或旧端点引用；正式规格与迁移记录中对旧文件的说明可以保留。

- [ ] **步骤 4：更新架构、启动与配置文档**

文档必须准确说明：Vite 模块化前端、两大页面部分、新 API、数据质量门槛、Z 哥权威计算、报告生命周期、DeepSeek V4 Flash 默认配置、真实 API key 只存于 `.env` 或进程环境、无自动下单。删除仍声称前端是 CDN 单文件的内容。

- [ ] **步骤 5：运行后端针对性测试**

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
.\.venv\Scripts\python.exe -m pytest tests\test_research_models.py tests\test_research_snapshot.py tests\test_research_zg.py tests\test_research_analyzers.py tests\test_research_decision.py tests\test_research_store.py tests\test_research_service.py tests\test_research_api.py tests\test_llm_client.py -q -p no:cacheprovider
```

预期：全部通过。

- [ ] **步骤 6：运行完整后端回归并对比已知基线**

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
```

预期：研究相关测试全部通过；若 portfolio 的 7 个既有失败仍存在，失败数量不得超过基线，且堆栈仍只指向缺失的 attribution 接口。任何新增失败必须在继续前修复。

- [ ] **步骤 7：运行前端测试与构建**

```powershell
Set-Location web
npm test
npm run build
Set-Location ..
```

预期：Vitest 全部通过，Vite build 成功。

- [ ] **步骤 8：启动本地服务并执行视觉验收**

```powershell
Start-Process -FilePath '.\.venv\Scripts\python.exe' -ArgumentList @('-m','uvicorn','api.main:app','--port','8000') -WindowStyle Hidden
Start-Process -FilePath 'npm.cmd' -ArgumentList @('run','dev','--','--port','3000') -WorkingDirectory '.\web' -WindowStyle Hidden
```

使用 webapp-testing/Playwright 检查 375、768、1024、1440 宽度：

- 股票搜索和现有 K 线无回归；
- 黄白线和砖型图开关正常；
- 三周期切换正常；
- 一句话建议、买卖点及依据、基本面概览、外部环境与新闻影响默认可见；
- 详细研报默认收起并能展开；
- 字体、数字对齐、间距、红绿辅助标签、focus 状态和加载进度符合规格；
- 数据质量失败时没有买卖点；
- 报告失效时顶部有明显状态。

- [ ] **步骤 9：提交迁移、清理、文档和最终验证改动**

```powershell
git add -A -- api\main.py core\stock_research.py tests\test_stock_research.py README.md docs\AI_CONTEXT.md web\ARCHITECTURE.md CHANGELOG.md
git diff --cached --check
git commit -m "docs: finalize stock decision engine migration"
```

`core/agents.py` 和根目录三个临时文件原本未被 Git 跟踪，删除后不会进入暂存区；提交前仍需用 `Test-Path` 确认它们不存在。

- [ ] **步骤 10：检查分支最终状态**

```powershell
git status --short --branch
git log --oneline --decorate -15
Test-Path core\agents.py, task_plan.md, findings.md, progress.md
```

预期：`Test-Path` 对四个已清理文件全部返回 `False`；本计划创建和修改的文件已提交；最初存在的 Dashboard、Portfolio、sync_daily 和快捷方式相关改动仍被保留，且未混入本功能提交。

---

## 完成定义

- 后端新研究链路不存在同步函数被错误 `await`、伪并行或裸 `except: pass`。
- 三个周期均通过严格模型校验；被质量门槛阻断的周期没有明确买卖点。
- 每个买卖动作都有价格区间、触发条件、仓位、证据、置信度和失效条件。
- Z 哥黄白线与砖型图使用后端权威公式，不再使用前端近似值。
- 页面严格分为 K 线图和 AI 研报两部分，默认信息量符合 V3 原型。
- 字体、排版、响应式、focus 和颜色可访问性完成视觉验收。
- 报告可持久化、查询历史、自动过期并被事件标记失效。
- 默认 LLM 为 `deepseek-v4-flash`，结构化请求启用 JSON Output，thinking 可配置，真实 API key 未进入 Git、日志、测试或文档。
- 旧 AI 分析端点、重复实现、对应旧测试和已被正式文档覆盖的根目录临时规划文件已清理；可复用提示词与历史研究资料仍保留。
- 后端研究测试、前端测试和构建通过，没有新增全局回归失败。
