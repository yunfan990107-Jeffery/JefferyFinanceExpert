from datetime import UTC, datetime, timedelta

from core.research_models import (
    Evidence,
    HorizonDecision,
    InvalidationRule,
    PriceRange,
    QualityGate,
    ReportDetails,
    ResearchReport,
    SourceStamp,
    TradeAction,
)


def make_evidence(kind="technical"):
    return Evidence(
        kind=kind,
        summary="\u6d4b\u8bd5\u8bc1\u636e",
        source="fixture",
        as_of="2026-08-04",
    )


def make_action(horizon="medium", scope="general", delta=10):
    return TradeAction(
        action="initial_buy" if delta > 0 else "reduce",
        price_range=PriceRange(low=98, high=102),
        triggers=["\u6d4b\u8bd5\u89e6\u53d1\u6761\u4ef6"],
        position_delta_pct=delta,
        reasons=[make_evidence()],
        invalidation_conditions=[
            InvalidationRule(
                kind="price_below",
                description="\u6d4b\u8bd5\u5931\u6548\u6761\u4ef6",
                threshold=94,
            )
        ],
        confidence=0.76,
        horizon=horizon,
        scope=scope,
    )


def make_decision(horizon):
    return HorizonDecision(
        horizon=horizon,
        one_sentence_advice="\u7b49\u5f85\u6761\u4ef6\u786e\u8ba4\u540e\u5206\u6279\u6267\u884c\u3002",
        confidence=0.76,
        general_trade_plan=[make_action(horizon=horizon)],
        personalized_trade_plan=[make_action(horizon=horizon, scope="personalized")],
        fundamental_overview="\u57fa\u672c\u9762\u6982\u89c8",
        external_news_impact="\u5916\u90e8\u73af\u5883\u6982\u89c8",
        key_reasons=[make_evidence()],
        main_risks=["\u6d4b\u8bd5\u98ce\u9669"],
        invalidation_conditions=[
            InvalidationRule(
                kind="price_below",
                description="\u6d4b\u8bd5\u5931\u6548\u6761\u4ef6",
                threshold=94,
            )
        ],
    )


def make_report():
    now = datetime(2026, 8, 5, tzinfo=UTC)
    return ResearchReport(
        report_id="R1",
        code="600000",
        name="\u793a\u4f8b\u80a1\u4efd",
        generated_at=now,
        data_as_of="2026-08-04",
        financial_as_of="2026-06-30",
        snapshot_hash="snapshot-v1",
        status="valid",
        quality_gate=QualityGate(
            passed=True,
            score=100,
            missing_items=[],
            stale_items=[],
            conflicts=[],
            blocked_horizons=[],
        ),
        z_ge_signals=[],
        horizons={horizon: make_decision(horizon) for horizon in ("short", "medium", "long")},
        details=ReportDetails(
            technical="\u6280\u672f\u9762\u8be6\u7ec6\u5206\u6790",
            fundamental="\u57fa\u672c\u9762\u8be6\u7ec6\u5206\u6790",
            industry_macro="\u884c\u4e1a\u5b8f\u89c2\u8be6\u7ec6\u5206\u6790",
            news_events="\u65b0\u95fb\u4e8b\u4ef6\u8be6\u7ec6\u5206\u6790",
            devil_advocate="\u53cd\u65b9\u89c2\u70b9",
            risk_review="\u98ce\u9669\u5ba1\u67e5",
        ),
        sources=[
            SourceStamp(
                name="fixture",
                as_of="2026-08-04",
                fetched_at=now,
                url="https://example.test/source",
            )
        ],
        expires_at={
            "short": now + timedelta(days=1),
            "medium": now + timedelta(days=7),
            "long": now + timedelta(days=30),
        },
    )
