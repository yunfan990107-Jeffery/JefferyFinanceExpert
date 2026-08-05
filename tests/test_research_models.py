import pytest
from pydantic import BaseModel, ValidationError

from core.research_models import (
    Evidence,
    HorizonDecision,
    InvalidationRule,
    PriceRange,
    ResearchReport,
    TradeAction,
    ZgSignal,
)
from tests.research_report_samples import make_decision, make_report

NON_FINITE_NUMBERS = (
    pytest.param(float("nan"), id="nan"),
    pytest.param(float("inf"), id="positive-infinity"),
    pytest.param(float("-inf"), id="negative-infinity"),
)


def make_trade_action(**overrides):
    values = {
        "action": "initial_buy",
        "price_range": PriceRange(low=98, high=102),
        "triggers": ["\u7f29\u91cf\u4f01\u7a33"],
        "position_delta_pct": 10,
        "reasons": [
            Evidence(
                kind="technical",
                summary="\u9ec4\u7ebf\u652f\u6491",
                source="daily_k",
                as_of="2026-08-04",
            )
        ],
        "invalidation_conditions": [
            InvalidationRule(
                kind="price_below",
                description="\u6536\u76d8\u8fde\u7eed\u4e24\u65e5\u4f4e\u4e8e 94",
                threshold=94,
            )
        ],
        "confidence": 0.76,
        "horizon": "medium",
        "scope": "general",
    }
    values.update(overrides)
    return TradeAction(**values)


def make_zg_signal(values, **overrides):
    fields = {
        "name": "yellow_line_support",
        "version": "1.0",
        "hit": True,
        "strength": 0.8,
        "horizon": "medium",
        "values": values,
        "trigger_rule": "yellow > white",
        "invalidation_condition": "yellow < white",
        "as_of": "2026-08-04",
    }
    fields.update(overrides)
    return ZgSignal(**fields)


def test_price_range_rejects_reversed_bounds():
    with pytest.raises(ValidationError):
        PriceRange(low=102, high=98)


def test_trade_action_rejects_empty_reasons():
    with pytest.raises(ValidationError) as exc_info:
        make_trade_action(reasons=[])

    assert exc_info.value.errors()[0]["loc"] == ("reasons",)


def test_trade_action_rejects_empty_invalidation_conditions():
    with pytest.raises(ValidationError) as exc_info:
        make_trade_action(invalidation_conditions=[])

    assert exc_info.value.errors()[0]["loc"] == ("invalidation_conditions",)


def test_valid_trade_action_is_serializable():
    action = make_trade_action()

    assert action.model_dump()["price_range"] == {"low": 98.0, "high": 102.0}


@pytest.mark.parametrize(
    ("action", "position_delta_pct"),
    [
        ("initial_buy", 0),
        ("initial_buy", -1),
        ("add", 0),
        ("add", -1),
        ("reduce", 0),
        ("reduce", 1),
        ("take_profit", 0),
        ("take_profit", 1),
        ("stop_loss", 0),
        ("stop_loss", 1),
        ("exit", 0),
        ("exit", 1),
    ],
)
def test_trade_action_rejects_position_delta_with_wrong_direction(
    action,
    position_delta_pct,
):
    with pytest.raises(ValidationError):
        make_trade_action(action=action, position_delta_pct=position_delta_pct)


@pytest.mark.parametrize(
    ("action", "position_delta_pct"),
    [
        ("initial_buy", 1),
        ("add", 1),
        ("reduce", -1),
        ("take_profit", -1),
        ("stop_loss", -1),
        ("exit", -1),
    ],
)
def test_trade_action_accepts_position_delta_with_matching_direction(
    action,
    position_delta_pct,
):
    trade_action = make_trade_action(
        action=action,
        position_delta_pct=position_delta_pct,
    )

    assert trade_action.position_delta_pct == position_delta_pct


def test_trade_action_rejects_invalid_position_delta_assignment():
    action = make_trade_action()

    with pytest.raises(ValidationError):
        action.position_delta_pct = -10

    assert action.position_delta_pct == 10


def test_trade_action_model_copy_rejects_invalid_delta():
    action = make_trade_action()

    with pytest.raises(ValidationError):
        action.model_copy(update={"position_delta_pct": -10})


def test_horizon_decision_model_copy_rejects_wrong_scope():
    decision = make_decision("medium")
    wrong_scope_action = make_trade_action(scope="personalized")

    with pytest.raises(ValidationError):
        decision.model_copy(update={"general_trade_plan": [wrong_scope_action]})


def test_report_model_copy_rejects_missing_horizon():
    report = make_report()
    incomplete_horizons = {
        horizon: decision
        for horizon, decision in report.horizons.items()
        if horizon != "long"
    }

    with pytest.raises(ValidationError):
        report.model_copy(update={"horizons": incomplete_horizons})


def test_model_copy_update_rejects_extra_fields():
    with pytest.raises(ValidationError):
        make_report().model_copy(update={"unexpected": True})


def test_report_model_copy_returns_validated_immutable_update():
    report = make_report()

    expired_report = report.model_copy(update={"status": "expired"})

    assert expired_report.status == "expired"
    assert report.status == "valid"
    assert expired_report is not report


def test_model_copy_without_update_preserves_shallow_and_deep_behavior():
    report = make_report()

    shallow_report = report.model_copy()
    deep_report = report.model_copy(deep=True)

    assert shallow_report.horizons is report.horizons
    assert deep_report.horizons is not report.horizons


def test_model_copy_deep_copies_nested_update_values():
    signal = make_zg_signal({"nested": [1]})
    update = {"values": {"nested": [2]}}

    copied_signal = signal.model_copy(update=update, deep=True)
    update["values"]["nested"].append(3)

    assert copied_signal.values == {"nested": [2]}


@pytest.mark.parametrize(
    "updates",
    [
        {"position_delta_pct": -10},
        {"scope": "personalized"},
    ],
)
def test_horizon_decision_revalidates_copied_trade_action(updates):
    decision = make_decision("medium")
    invalid_action = BaseModel.model_copy(
        decision.general_trade_plan[0],
        update=updates,
    )
    payload = decision.model_dump()
    payload["general_trade_plan"] = [invalid_action]

    with pytest.raises(ValidationError):
        HorizonDecision.model_validate(payload)


@pytest.mark.parametrize(
    "updates",
    [
        {"position_delta_pct": -10},
        {"scope": "personalized"},
    ],
)
def test_report_revalidates_copied_nested_trade_action(updates):
    report = make_report()
    decision = report.horizons["medium"]
    invalid_action = BaseModel.model_copy(
        decision.general_trade_plan[0],
        update=updates,
    )
    invalid_decision = BaseModel.model_copy(
        decision,
        update={"general_trade_plan": [invalid_action]},
    )
    horizons = {**report.horizons, "medium": invalid_decision}
    invalid_report = BaseModel.model_copy(report, update={"horizons": horizons})

    with pytest.raises(ValidationError):
        ResearchReport.model_validate(invalid_report)


@pytest.mark.parametrize(
    ("plan_name", "field", "invalid_value"),
    [
        ("general_trade_plan", "scope", "personalized"),
        ("personalized_trade_plan", "scope", "general"),
        ("general_trade_plan", "horizon", "short"),
        ("personalized_trade_plan", "horizon", "long"),
    ],
)
def test_horizon_decision_rejects_mismatched_trade_plan(
    plan_name,
    field,
    invalid_value,
):
    payload = make_decision("medium").model_dump()
    payload[plan_name][0][field] = invalid_value

    with pytest.raises(ValidationError):
        HorizonDecision.model_validate(payload)


def test_zg_signal_rejects_non_json_value():
    with pytest.raises(ValidationError):
        make_zg_signal({"unsupported": object()})


def test_zg_signal_json_values_round_trip():
    signal = make_zg_signal(
        {
            "null": None,
            "bool": True,
            "integer": 2,
            "number": 3.5,
            "text": "support",
            "array": [1, "two", False],
            "object": {"nested": [None, 4.5]},
        }
    )

    restored = ZgSignal.model_validate_json(signal.model_dump_json())

    assert restored == signal


@pytest.mark.parametrize("field", ["low", "high"])
@pytest.mark.parametrize("value", NON_FINITE_NUMBERS)
def test_price_range_rejects_non_finite_numbers_at_field(field, value):
    values = {"low": 98.0, "high": 102.0}
    values[field] = value

    with pytest.raises(ValidationError) as exc_info:
        PriceRange(**values)

    assert exc_info.value.errors()[0]["loc"] == (field,)


@pytest.mark.parametrize("value", NON_FINITE_NUMBERS)
def test_invalidation_rule_rejects_non_finite_threshold(value):
    with pytest.raises(ValidationError):
        InvalidationRule(
            kind="price_below",
            description="finite threshold required",
            threshold=value,
        )


@pytest.mark.parametrize("kind", ["price_below", "price_above"])
@pytest.mark.parametrize("threshold", [None, 0.0, -1.0])
def test_price_invalidation_rule_requires_positive_threshold(kind, threshold):
    with pytest.raises(ValidationError):
        InvalidationRule(
            kind=kind,
            description="finite positive threshold required",
            threshold=threshold,
        )


@pytest.mark.parametrize(
    "kind",
    ["new_financials", "major_event", "zg_reversal", "portfolio_limit", "manual"],
)
def test_non_price_invalidation_rule_allows_missing_threshold(kind):
    rule = InvalidationRule(
        kind=kind,
        description="threshold is not required",
        threshold=None,
    )

    assert rule.threshold is None


@pytest.mark.parametrize("field", ["summary", "source", "as_of"])
@pytest.mark.parametrize("value", ["", "   "])
def test_evidence_rejects_empty_or_whitespace_text(field, value):
    fields = {
        "kind": "technical",
        "summary": "yellow line support",
        "source": "daily_k",
        "as_of": "2026-08-04",
    }
    fields[field] = value

    with pytest.raises(ValidationError):
        Evidence(**fields)


@pytest.mark.parametrize("value", ["", "   "])
def test_invalidation_rule_rejects_empty_or_whitespace_description(value):
    with pytest.raises(ValidationError):
        InvalidationRule(kind="manual", description=value)


@pytest.mark.parametrize("value", ["", "   "])
def test_trade_action_rejects_empty_or_whitespace_trigger(value):
    with pytest.raises(ValidationError):
        make_trade_action(triggers=[value])


def test_required_text_is_stripped_and_normalized():
    evidence = Evidence(
        kind="technical",
        summary="  yellow line support  ",
        source="  daily_k  ",
        as_of="  2026-08-04  ",
    )
    rule = InvalidationRule(
        kind="manual",
        description="  wait for manual review  ",
    )
    action = make_trade_action(triggers=["  lower volume stabilization  "])

    assert evidence.summary == "yellow line support"
    assert evidence.source == "daily_k"
    assert evidence.as_of == "2026-08-04"
    assert rule.description == "wait for manual review"
    assert action.triggers == ["lower volume stabilization"]


@pytest.mark.parametrize("value", NON_FINITE_NUMBERS)
def test_zg_signal_rejects_non_finite_strength(value):
    with pytest.raises(ValidationError):
        make_zg_signal({"finite": 1.0}, strength=value)


@pytest.mark.parametrize("value", NON_FINITE_NUMBERS)
def test_zg_signal_rejects_nested_non_finite_json_value(value):
    with pytest.raises(ValidationError):
        make_zg_signal({"nested": {"value": value}})


@pytest.mark.parametrize(
    ("field", "mutation"),
    [
        ("horizons", "missing"),
        ("horizons", "extra"),
        ("expires_at", "missing"),
        ("expires_at", "extra"),
    ],
)
def test_report_requires_exact_horizon_keys(field, mutation):
    payload = make_report().model_dump()
    if mutation == "missing":
        payload[field].pop("long")
    elif field == "horizons":
        payload[field]["intraday"] = make_decision("short").model_dump()
    else:
        payload[field]["intraday"] = payload[field]["short"]

    with pytest.raises(ValidationError):
        ResearchReport.model_validate(payload)


def test_report_rejects_decision_horizon_mismatched_with_outer_key():
    payload = make_report().model_dump()
    decision = payload["horizons"]["medium"]
    decision["horizon"] = "short"
    for plan_name in ("general_trade_plan", "personalized_trade_plan"):
        for action in decision[plan_name]:
            action["horizon"] = "short"

    with pytest.raises(ValidationError):
        ResearchReport.model_validate(payload)


@pytest.mark.parametrize(
    "plan_name",
    ["general_trade_plan", "personalized_trade_plan"],
)
def test_report_rejects_nested_action_horizon_mismatch(plan_name):
    report = make_report()
    decision = report.horizons["medium"]
    action = BaseModel.model_copy(
        getattr(decision, plan_name)[0],
        update={"horizon": "short"},
    )
    invalid_decision = BaseModel.model_copy(
        decision,
        update={plan_name: [action]},
    )
    horizons = {**report.horizons, "medium": invalid_decision}
    invalid_report = BaseModel.model_copy(report, update={"horizons": horizons})

    with pytest.raises(ValidationError):
        ResearchReport.model_validate(invalid_report)


def test_strict_model_rejects_string_number_for_float():
    with pytest.raises(ValidationError) as exc_info:
        PriceRange(low="98", high=102)

    assert exc_info.value.errors()[0]["loc"] == ("low",)


def test_report_sample_has_all_horizons_and_json_round_trips():
    report = make_report()

    assert set(report.horizons) == {"short", "medium", "long"}
    assert set(report.expires_at) == {"short", "medium", "long"}
    assert ResearchReport.model_validate_json(report.model_dump_json()) == report


def test_report_rejects_extra_fields():
    payload = make_report().model_dump()
    payload["unexpected"] = True

    with pytest.raises(ValidationError) as exc_info:
        ResearchReport.model_validate(payload)

    assert exc_info.value.errors()[0]["loc"] == ("unexpected",)
