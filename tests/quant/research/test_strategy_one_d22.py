from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from core.quant.contracts import OrderRequest, OrderSide
from core.quant.engine.portfolio import Portfolio, Position
from core.quant.research.strategy_one_d22 import (
    D19_OFFICIAL_ID,
    D22_RISK_CAPS,
    D22_VARIANTS,
    LossFeedbackPositionCap,
    _candidate_strategy_payload,
    _manifest_payload,
    build_audit,
    evaluate_confirmation,
    evaluate_d22_upgrade,
    portfolio_underwater,
    select_d22_candidate,
    strategy_for_d22_variant,
)


class _Market:
    def __init__(self, prices: dict[str, float]) -> None:
        self.prices = prices

    def close_prices(self, trade_date: date, field: str = "close") -> dict[str, float]:
        assert field == "close"
        return dict(self.prices)


def _portfolio(costs: dict[str, float]) -> Portfolio:
    portfolio = Portfolio(1_000_000.0)
    portfolio.positions = {
        code: Position(shares=100, cost_amount=cost * 100)
        for code, cost in costs.items()
    }
    return portfolio


def test_d22_variants_and_risk_caps_are_frozen() -> None:
    assert D22_VARIANTS == (
        "ma_depth_20_baseline",
        "loss_feedback_cap7",
        "loss_feedback_cap5",
    )
    assert D22_RISK_CAPS == {
        "ma_depth_20_baseline": None,
        "loss_feedback_cap7": 7,
        "loss_feedback_cap5": 5,
    }


def test_portfolio_underwater_requires_three_valued_positions() -> None:
    day = date(2024, 1, 5)

    assert not portfolio_underwater(
        _portfolio({"a": 10.0, "b": 10.0}),
        _Market({"a": 9.0, "b": 9.0}),
        day,
    )
    assert not portfolio_underwater(
        _portfolio({"a": 10.0, "b": 10.0, "c": 10.0}),
        _Market({"a": 11.0, "b": 11.0, "c": 11.0}),
        day,
    )
    assert portfolio_underwater(
        _portfolio({"a": 10.0, "b": 10.0, "c": 10.0}),
        _Market({"a": 9.0, "b": 9.0, "c": 9.0}),
        day,
    )


def test_portfolio_underwater_ignores_missing_or_invalid_prices() -> None:
    day = date(2024, 1, 5)
    portfolio = _portfolio({"a": 10.0, "b": 10.0, "c": 10.0, "d": 10.0})

    assert not portfolio_underwater(
        portfolio,
        _Market({"a": 9.0, "b": 9.0, "c": float("nan"), "d": 0.0}),
        day,
    )
    assert portfolio_underwater(
        portfolio,
        _Market({"a": 9.0, "b": 9.0, "c": 9.0}),
        day,
    )


def test_portfolio_underwater_is_cost_weighted() -> None:
    day = date(2024, 1, 5)
    portfolio = Portfolio(1_000_000.0)
    portfolio.positions = {
        "a": Position(shares=100, cost_amount=1_000.0),
        "b": Position(shares=100, cost_amount=1_000.0),
        "c": Position(shares=1_000, cost_amount=10_000.0),
    }

    assert portfolio_underwater(
        portfolio,
        _Market({"a": 12.0, "b": 12.0, "c": 9.0}),
        day,
    )
    assert not portfolio_underwater(
        portfolio,
        _Market({"a": 12.0, "b": 12.0, "c": 10.0}),
        day,
    )


def _order(
    order_id: str,
    side: OrderSide,
    day: date,
    *,
    reason: str | None = None,
) -> OrderRequest:
    return OrderRequest(
        order_id=order_id,
        ts_code=order_id,
        side=side,
        signal_date=day,
        target_date=day + timedelta(days=1),
        quantity=100,
        reason=reason,
    )


class _Executor:
    def __init__(self, by_date: dict[date, list[OrderRequest]]) -> None:
        self.by_date = by_date

    def __call__(self, trade_date: date, portfolio, market) -> list[OrderRequest]:
        return list(self.by_date.get(trade_date, []))


def test_loss_feedback_cap_passes_all_orders_when_risk_is_inactive() -> None:
    day = date(2024, 1, 2)
    orders = [
        _order("sell", OrderSide.SELL, day, reason="max_holding"),
        *[_order(f"buy-{index}", OrderSide.BUY, day) for index in range(8)],
    ]
    wrapper = LossFeedbackPositionCap(_Executor({day: orders}), risk_cap=5)

    actual = wrapper(day, _portfolio({}), _Market({}))

    assert actual == orders
    assert wrapper.audit["risk_active_days"] == 0
    assert wrapper.audit["suppressed_buy_orders"] == 0


def test_loss_feedback_cap_keeps_sells_and_ordered_capacity_when_underwater() -> None:
    day = date(2024, 1, 2)
    sell = _order("stop", OrderSide.SELL, day, reason="stop_loss")
    buys = [_order(f"buy-{index}", OrderSide.BUY, day) for index in range(4)]
    wrapper = LossFeedbackPositionCap(
        _Executor({day: [sell, *buys]}),
        risk_cap=5,
    )
    portfolio = _portfolio({"a": 10.0, "b": 10.0, "c": 10.0})

    actual = wrapper(day, portfolio, _Market({"a": 9.0, "b": 9.0, "c": 9.0}))

    assert actual == [sell, *buys[:2]]
    assert wrapper.audit == {
        "risk_active_days": 1,
        "underwater_trigger_days": 1,
        "stop_cluster_trigger_days": 0,
        "suppressed_buy_orders": 2,
    }


def test_two_stop_signals_in_five_sessions_trigger_and_then_expire() -> None:
    days = [date(2024, 1, 2) + timedelta(days=index) for index in range(7)]
    buys = [_order(f"buy-{index}", OrderSide.BUY, days[1]) for index in range(7)]
    later_buys = [
        _order(f"later-{index}", OrderSide.BUY, days[6]) for index in range(7)
    ]
    by_date = {
        days[0]: [_order("stop-1", OrderSide.SELL, days[0], reason="stop_loss")],
        days[1]: [
            _order("stop-2", OrderSide.SELL, days[1], reason="stop_loss"),
            *buys,
        ],
        days[6]: [
            _order("stop-3", OrderSide.SELL, days[6], reason="stop_loss"),
            *later_buys,
        ],
    }
    wrapper = LossFeedbackPositionCap(_Executor(by_date), risk_cap=5)
    portfolio = _portfolio({})
    market = _Market({})

    assert wrapper(days[0], portfolio, market) == by_date[days[0]]
    triggered = wrapper(days[1], portfolio, market)
    for day in days[2:6]:
        assert wrapper(day, portfolio, market) == []
    expired = wrapper(days[6], portfolio, market)

    assert triggered == [by_date[days[1]][0], *buys[:5]]
    assert expired == by_date[days[6]]
    assert wrapper.audit["stop_cluster_trigger_days"] == 4
    assert wrapper.audit["suppressed_buy_orders"] == 2


def test_current_day_two_stops_activate_cap7_and_cap_validation() -> None:
    day = date(2024, 1, 2)
    sells = [
        _order("stop-1", OrderSide.SELL, day, reason="stop_loss"),
        _order("stop-2", OrderSide.SELL, day, reason="stop_loss"),
    ]
    buys = [_order(f"buy-{index}", OrderSide.BUY, day) for index in range(9)]
    wrapper = LossFeedbackPositionCap(
        _Executor({day: [*sells, *buys]}),
        risk_cap=7,
    )

    assert wrapper(day, _portfolio({}), _Market({})) == [*sells, *buys[:7]]
    assert wrapper.audit["stop_cluster_trigger_days"] == 1
    with pytest.raises(ValueError, match="risk_cap"):
        LossFeedbackPositionCap(_Executor({}), risk_cap=0)


def _d19_metrics() -> dict[str, float]:
    return {
        "annualized_return": 0.118,
        "max_drawdown": 0.214,
        "sharpe": 0.711,
        "profit_factor": 1.716,
    }


def _passing_d22_candidate(candidate_id: str) -> dict[str, float | str]:
    return {
        "candidate_id": candidate_id,
        "annualized_return": 0.14,
        "max_drawdown": 0.19,
        "sharpe": 0.82,
        "profit_factor": 1.90,
        "closed_event_count": 550,
        "positive_years_2021_2026": 6,
        "oos_closed_event_count": 240,
        "discovery_average_event_return": 2.0,
        "discovery_event_profit_factor": 1.8,
        "discovery_closed_event_count": 250,
        "discovery_portfolio_sharpe": 0.80,
        "discovery_portfolio_annualized_return": 0.14,
        "discovery_portfolio_max_drawdown": 0.18,
        "confirmation_average_event_return": 1.5,
        "confirmation_closed_event_count": 180,
        "confirmation_portfolio_sharpe": 0.90,
        "confirmation_portfolio_max_drawdown": 0.16,
        "final_average_event_return": 1.0,
    }


def _d22_selection_rows() -> list[dict[str, float | str]]:
    baseline = _passing_d22_candidate("ma_depth_20_baseline")
    baseline.update({
        "discovery_closed_event_count": 280,
        "discovery_portfolio_sharpe": 0.70,
        "discovery_portfolio_max_drawdown": 0.25,
        "confirmation_closed_event_count": 200,
        "confirmation_portfolio_sharpe": 0.75,
        "confirmation_portfolio_max_drawdown": 0.22,
    })
    cap7 = _passing_d22_candidate("loss_feedback_cap7")
    cap5 = _passing_d22_candidate("loss_feedback_cap5")
    cap5["discovery_portfolio_sharpe"] = 0.85
    return [baseline, cap7, cap5]


def test_confirmation_requires_all_four_frozen_gates() -> None:
    baseline, candidate = _d22_selection_rows()[0:2]

    result = evaluate_confirmation(candidate, baseline)

    assert result["passed"]
    assert all(result["gates"].values())
    failures = {
        "confirmation_portfolio_max_drawdown": baseline[
            "confirmation_portfolio_max_drawdown"
        ],
        "confirmation_portfolio_sharpe": baseline[
            "confirmation_portfolio_sharpe"
        ],
        "confirmation_closed_event_count": 169,
        "confirmation_average_event_return": 0.0,
    }
    for field, value in failures.items():
        changed = dict(candidate)
        changed[field] = value
        assert not evaluate_confirmation(changed, baseline)["passed"], field


def test_select_d22_candidate_uses_discovery_only_and_confirmation_does_not_repick() -> None:
    rows = _d22_selection_rows()

    decision = select_d22_candidate(rows, _d19_metrics())

    assert decision["discovery_candidate"] == "loss_feedback_cap5"
    assert decision["confirmation"]["passed"]
    assert decision["selected_candidate"] == "loss_feedback_cap5"
    assert decision["official_strategy"] == "loss_feedback_cap5"

    rows[2]["confirmation_portfolio_sharpe"] = 0.1
    rows[1]["confirmation_portfolio_sharpe"] = 10.0
    decision = select_d22_candidate(rows, _d19_metrics())
    assert decision["selected_candidate"] == "loss_feedback_cap5"
    assert not decision["confirmation"]["passed"]
    assert decision["official_strategy"] == D19_OFFICIAL_ID


def test_discovery_requires_85_percent_sample_and_lower_drawdown() -> None:
    rows = _d22_selection_rows()
    rows[1]["discovery_closed_event_count"] = 237
    rows[2]["discovery_portfolio_max_drawdown"] = rows[0][
        "discovery_portfolio_max_drawdown"
    ]

    decision = select_d22_candidate(rows, _d19_metrics())

    assert decision["discovery_candidate"] is None
    assert decision["official_strategy"] == D19_OFFICIAL_ID


def test_select_d22_candidate_requires_exact_frozen_candidates() -> None:
    rows = _d22_selection_rows()
    with pytest.raises(ValueError, match="frozen D22 candidates"):
        select_d22_candidate(rows[:-1], _d19_metrics())
    with pytest.raises(ValueError, match="frozen D22 candidates"):
        select_d22_candidate([*rows, rows[-1]], _d19_metrics())


def test_d22_upgrade_requires_confirmation_and_every_final_gate() -> None:
    candidate = _passing_d22_candidate("loss_feedback_cap5")
    confirmation = {"passed": True, "gates": {"example": True}}
    assert evaluate_d22_upgrade(
        candidate,
        _d19_metrics(),
        confirmation,
    )["passed"]

    failures = {
        "annualized_return": _d19_metrics()["annualized_return"],
        "max_drawdown": _d19_metrics()["max_drawdown"],
        "sharpe": _d19_metrics()["sharpe"],
        "profit_factor": _d19_metrics()["profit_factor"],
        "closed_event_count": 499,
        "positive_years_2021_2026": 4,
        "oos_closed_event_count": 99,
        "discovery_average_event_return": 0.0,
        "confirmation_average_event_return": 0.0,
        "final_average_event_return": 0.0,
    }
    for field, value in failures.items():
        changed = dict(candidate)
        changed[field] = value
        assert not evaluate_d22_upgrade(
            changed,
            _d19_metrics(),
            confirmation,
        )["passed"], field
    assert not evaluate_d22_upgrade(
        candidate,
        _d19_metrics(),
        {"passed": False, "gates": {}},
    )["passed"]


def test_d22_audit_requires_candidates_baseline_and_decision() -> None:
    import pandas as pd

    rows = pd.DataFrame({"candidate_id": list(D22_VARIANTS)})
    decision = {
        "selected_candidate": "loss_feedback_cap5",
        "upgrade": {"passed": True},
    }

    assert build_audit(rows, True, decision)["passed"]
    assert not build_audit(rows.iloc[:-1], True, decision)["passed"]
    assert not build_audit(rows, False, decision)["passed"]


def test_d22_strategy_and_payload_freeze_ma_depth20_and_risk_cap() -> None:
    for variant, cap in D22_RISK_CAPS.items():
        spec = strategy_for_d22_variant(variant)
        assert spec.portfolio is not None
        assert spec.portfolio.max_positions == 10
        assert spec.portfolio.target_weight == pytest.approx(0.10)
        payload = _candidate_strategy_payload(spec, variant)
        assert payload["d22_variant"] == variant
        assert payload["d22_risk_cap"] == cap
        assert payload["d21_rank_weights"] == {
            "technical_pct": 0.80,
            "ma_depth_pct": 0.20,
            "volume_tail_pct": 0.00,
        }

    with pytest.raises(ValueError, match="unknown D22 variant"):
        strategy_for_d22_variant("unknown")


def test_d22_manifest_freezes_inputs_parameters_and_risk_audit() -> None:
    audit = {"passed": True, "decisions": {"official_strategy": D19_OFFICIAL_ID}}
    risk_audit = {
        "loss_feedback_cap7": {
            "risk_active_days": 3,
            "underwater_trigger_days": 2,
            "stop_cluster_trigger_days": 1,
            "suppressed_buy_orders": 4,
        }
    }

    manifest = _manifest_payload(
        start=date(2016, 1, 4),
        end=date(2026, 8, 27),
        database=Path("data/quant/quant.duckdb"),
        database_version="20260827",
        d21_manifest=Path("research/d21/manifest.json"),
        d21_manifest_sha256="d21-hash",
        candidate_cache=Path("data/cache.parquet"),
        candidate_cache_sha256="cache-hash",
        runtime_code_files={"research/strategy_one_d22.py": "code-hash"},
        risk_audit=risk_audit,
        audit=audit,
    )

    assert manifest["research_order"] == list(D22_VARIANTS)
    assert manifest["frozen_parameters"]["risk_caps"] == D22_RISK_CAPS
    assert manifest["frozen_parameters"]["underwater_min_positions"] == 3
    assert manifest["frozen_parameters"]["stop_cluster_window_sessions"] == 5
    assert manifest["frozen_parameters"]["stop_cluster_min_signals"] == 2
    assert manifest["inputs"]["d21_manifest_sha256"] == "d21-hash"
    assert manifest["risk_audit"] == risk_audit
    assert manifest["audit"] == audit
