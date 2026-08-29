import asyncio
import json

import pytest

from research_report_samples import make_report
from research_snapshot_samples import make_snapshot


def test_dynamic_weights_sum_to_one():
    from core.research_decision import DEFAULT_WEIGHTS

    assert DEFAULT_WEIGHTS["short"]["technical"] == 0.40
    assert DEFAULT_WEIGHTS["long"]["fundamental"] == 0.40
    assert all(abs(sum(weights.values()) - 1) < 1e-9 for weights in DEFAULT_WEIGHTS.values())


def test_blocked_horizon_removes_trade_actions():
    from core.research_decision import enforce_decision_rules

    report = make_report()
    gate = report.quality_gate.model_copy(update={"blocked_horizons": ["long"]})
    report = report.model_copy(update={"quality_gate": gate})

    cleaned = enforce_decision_rules(report, max_position_pct=25)

    assert cleaned.horizons["long"].general_trade_plan == []
    assert "数据质量" in cleaned.horizons["long"].one_sentence_advice


def test_personalized_actions_do_not_exceed_position_limit():
    from core.research_decision import enforce_decision_rules

    cleaned = enforce_decision_rules(
        make_report(), current_position_pct=20, max_position_pct=25
    )
    buys = [
        action
        for action in cleaned.horizons["medium"].personalized_trade_plan
        if action.position_delta_pct > 0
    ]
    assert sum(action.position_delta_pct for action in buys) <= 5


def test_fatal_risk_clears_all_trade_actions():
    from core.research_decision import enforce_decision_rules

    report = make_report()
    details = report.details.model_copy(update={"risk_review": "存在退市风险，当前不可交易"})
    cleaned = enforce_decision_rules(report.model_copy(update={"details": details}))

    assert cleaned.status == "blocked"
    assert all(
        not decision.general_trade_plan and not decision.personalized_trade_plan
        for decision in cleaned.horizons.values()
    )


def test_synthesizer_rejects_invalid_json(monkeypatch):
    from core.research_decision import DecisionValidationError, synthesize_report

    async def invalid(*_args, **_kwargs):
        return "not-json"

    monkeypatch.setattr("core.research_decision.achat", invalid)
    snapshot = make_snapshot()

    with pytest.raises(DecisionValidationError):
        asyncio.run(synthesize_report(snapshot, snapshot.evaluate_quality(), [], []))


def test_synthesizer_prompt_contains_report_schema(monkeypatch):
    from core.research_decision import synthesize_report

    captured = {}

    async def valid(_system, user, **_kwargs):
        captured.update(json.loads(user))
        return make_report().model_dump_json()

    monkeypatch.setattr("core.research_decision.achat", valid)
    snapshot = make_snapshot()
    asyncio.run(synthesize_report(snapshot, snapshot.evaluate_quality(), [], []))

    assert "properties" in captured["output_schema"]


def test_synthesizer_uses_analyzer_findings_instead_of_full_kline(monkeypatch):
    from core.research_decision import synthesize_report

    captured = {}

    async def valid(_system, user, **kwargs):
        captured["payload"] = json.loads(user)
        captured["options"] = kwargs
        return make_report().model_dump_json()

    monkeypatch.setattr("core.research_decision.achat", valid)
    snapshot = make_snapshot()
    asyncio.run(synthesize_report(snapshot, snapshot.evaluate_quality(), [], []))

    assert "kline" not in captured["payload"]["snapshot"]
    assert captured["options"]["thinking"] == "disabled"
