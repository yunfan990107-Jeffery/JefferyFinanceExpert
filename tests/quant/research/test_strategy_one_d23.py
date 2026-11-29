from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from core.quant.contracts import OrderRequest, OrderSide
from core.quant.engine.portfolio import Portfolio, Position
from core.quant.research.strategy_one_d23 import (
    D19_OFFICIAL_ID,
    D23_RISK_CAP,
    D23_RULES,
    D23_VARIANTS,
    RecentCohortPositionCap,
    RecentCohortState,
    _candidate_strategy_payload,
    _manifest_payload,
    build_audit,
    evaluate_confirmation,
    evaluate_d23_upgrade,
    recent_cohort_state,
    select_d23_candidate,
    strategy_for_d23_variant,
)


class _Market:
    def __init__(self, prices: dict[str, float]) -> None:
        self.prices = prices

    def close_prices(self, trade_date: date, field: str = "close") -> dict[str, float]:
        assert field == "close"
        return dict(self.prices)


def _portfolio(
    rows: dict[str, tuple[float, int, date | None]],
) -> Portfolio:
    portfolio = Portfolio(1_000_000.0)
    portfolio.positions = {
        code: Position(
            shares=shares,
            cost_amount=cost * shares,
            last_buy_date=last_buy_date,
        )
        for code, (cost, shares, last_buy_date) in rows.items()
    }
    return portfolio


def test_d23_candidates_rules_and_cap_are_frozen() -> None:
    assert D23_VARIANTS == (
        "ma_depth_20_baseline",
        "recent_cohort_any_loss_cap5",
        "recent_cohort_broad_deep_cap5",
    )
    assert D23_RISK_CAP == 5
    assert D23_RULES == {
        "ma_depth_20_baseline": None,
        "recent_cohort_any_loss_cap5": "any_loss",
        "recent_cohort_broad_deep_cap5": "broad_deep",
    }


def test_recent_cohort_state_excludes_old_holdings_and_is_cost_weighted() -> None:
    day = date(2024, 1, 15)
    recent_dates = {day - timedelta(days=offset) for offset in range(10)}
    portfolio = _portfolio({
        "old-winner": (10.0, 1_000, day - timedelta(days=20)),
        "a": (10.0, 100, day - timedelta(days=2)),
        "b": (10.0, 100, day - timedelta(days=3)),
        "c": (10.0, 1_000, day - timedelta(days=4)),
    })

    state = recent_cohort_state(
        portfolio,
        _Market({"old-winner": 100.0, "a": 12.0, "b": 12.0, "c": 9.0}),
        day,
        recent_dates,
    )

    assert state == RecentCohortState(
        valued_count=3,
        aggregate_return=pytest.approx(11_400.0 / 12_000.0 - 1.0),
        below_cost_ratio=pytest.approx(1.0 / 3.0),
    )


def test_recent_cohort_state_ignores_missing_invalid_and_empty_positions() -> None:
    day = date(2024, 1, 15)
    recent_dates = {day}
    portfolio = _portfolio({
        "valid": (10.0, 100, day),
        "missing": (10.0, 100, day),
        "nan": (10.0, 100, day),
        "zero": (10.0, 100, day),
        "empty": (10.0, 0, day),
        "unknown-date": (10.0, 100, None),
    })

    state = recent_cohort_state(
        portfolio,
        _Market({"valid": 9.0, "nan": float("nan"), "zero": 0.0}),
        day,
        recent_dates,
    )

    assert state.valued_count == 1
    assert state.aggregate_return == pytest.approx(-0.10)
    assert state.below_cost_ratio == pytest.approx(1.0)


def test_recent_cohort_state_returns_empty_state_when_no_cost_is_valued() -> None:
    day = date(2024, 1, 15)
    portfolio = _portfolio({"a": (0.0, 100, day)})

    state = recent_cohort_state(portfolio, _Market({"a": 9.0}), day, {day})

    assert state.valued_count == 0
    assert state.aggregate_return is None
    assert state.below_cost_ratio is None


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


def test_any_loss_uses_strict_zero_and_broad_deep_uses_frozen_thresholds() -> None:
    day = date(2024, 1, 15)
    buys = [_order(f"buy-{index}", OrderSide.BUY, day) for index in range(7)]
    portfolio = _portfolio({
        "a": (10.0, 100, day),
        "b": (10.0, 100, day),
        "c": (10.0, 100, day),
    })

    any_loss = RecentCohortPositionCap(
        _Executor({day: buys}),
        rule="any_loss",
    )
    broad_deep = RecentCohortPositionCap(
        _Executor({day: buys}),
        rule="broad_deep",
    )

    assert any_loss(day, portfolio, _Market({"a": 9.999, "b": 10.0, "c": 10.0})) == buys[:2]
    assert broad_deep(
        day,
        portfolio,
        _Market({"a": 9.999, "b": 10.0, "c": 10.0}),
    ) == buys

    exact_threshold_prices = {"a": 9.7, "b": 9.7, "c": 10.0}
    broad_deep_exact = RecentCohortPositionCap(
        _Executor({day: buys}),
        rule="broad_deep",
    )
    assert broad_deep_exact(
        day,
        portfolio,
        _Market(exact_threshold_prices),
    ) == buys[:2]


def test_broad_deep_requires_three_recent_positions_and_two_thirds_below_cost() -> None:
    day = date(2024, 1, 15)
    buys = [_order(f"buy-{index}", OrderSide.BUY, day) for index in range(7)]
    two_recent = _portfolio({
        "a": (10.0, 100, day),
        "b": (10.0, 100, day),
        "old": (10.0, 100, day - timedelta(days=20)),
    })
    wrapper = RecentCohortPositionCap(
        _Executor({day: buys}),
        rule="broad_deep",
    )

    assert wrapper(
        day,
        two_recent,
        _Market({"a": 9.0, "b": 9.0, "old": 9.0}),
    ) == buys

    only_one_loser = _portfolio({
        "a": (10.0, 1_000, day),
        "b": (10.0, 100, day),
        "c": (10.0, 100, day),
    })
    wrapper = RecentCohortPositionCap(
        _Executor({day: buys}),
        rule="broad_deep",
    )
    assert wrapper(
        day,
        only_one_loser,
        _Market({"a": 9.6, "b": 10.0, "c": 10.0}),
    ) == buys


def test_recent_cohort_cap_keeps_all_sells_and_original_buy_order() -> None:
    day = date(2024, 1, 15)
    sell = _order("sell", OrderSide.SELL, day, reason="stop_loss")
    buys = [_order(f"buy-{index}", OrderSide.BUY, day) for index in range(5)]
    portfolio = _portfolio({
        "a": (10.0, 100, day),
        "b": (10.0, 100, day),
        "c": (10.0, 100, day),
        "old": (10.0, 100, day - timedelta(days=20)),
    })
    wrapper = RecentCohortPositionCap(
        _Executor({day: [sell, *buys]}),
        rule="any_loss",
    )

    actual = wrapper(
        day,
        portfolio,
        _Market({"a": 9.0, "b": 9.0, "c": 9.0, "old": 100.0}),
    )

    assert actual == [sell, buys[0]]
    assert wrapper.audit == {
        "risk_active_days": 1,
        "suppressed_buy_orders": 4,
    }


def test_recent_window_contains_ten_calls_and_then_expires() -> None:
    days = [date(2024, 1, 1) + timedelta(days=index) for index in range(11)]
    buys_9 = [_order(f"early-{index}", OrderSide.BUY, days[9]) for index in range(7)]
    buys_10 = [_order(f"late-{index}", OrderSide.BUY, days[10]) for index in range(7)]
    wrapper = RecentCohortPositionCap(
        _Executor({days[9]: buys_9, days[10]: buys_10}),
        rule="any_loss",
    )
    portfolio = _portfolio({
        "a": (10.0, 100, days[0]),
        "b": (10.0, 100, days[0]),
        "c": (10.0, 100, days[0]),
    })
    market = _Market({"a": 9.0, "b": 9.0, "c": 9.0})

    for day in days[:9]:
        assert wrapper(day, portfolio, market) == []
    assert wrapper(days[9], portfolio, market) == buys_9[:2]
    assert wrapper(days[10], portfolio, market) == buys_10


def test_recent_cohort_cap_rejects_unknown_rule() -> None:
    with pytest.raises(ValueError, match="rule"):
        RecentCohortPositionCap(_Executor({}), rule="unknown")


def _d19_metrics() -> dict[str, float]:
    return {
        "annualized_return": 0.118,
        "max_drawdown": 0.214,
        "sharpe": 0.711,
        "profit_factor": 1.716,
    }


def _candidate(candidate_id: str) -> dict[str, float | str]:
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


def _selection_rows() -> list[dict[str, float | str]]:
    baseline = _candidate("ma_depth_20_baseline")
    baseline.update({
        "discovery_closed_event_count": 280,
        "discovery_portfolio_sharpe": 0.70,
        "discovery_portfolio_max_drawdown": 0.25,
        "confirmation_closed_event_count": 200,
        "confirmation_portfolio_sharpe": 0.75,
        "confirmation_portfolio_max_drawdown": 0.22,
    })
    any_loss = _candidate("recent_cohort_any_loss_cap5")
    broad_deep = _candidate("recent_cohort_broad_deep_cap5")
    broad_deep["discovery_portfolio_sharpe"] = 0.85
    return [baseline, any_loss, broad_deep]


def test_d23_selects_by_discovery_and_confirmation_does_not_repick() -> None:
    rows = _selection_rows()
    decision = select_d23_candidate(rows, _d19_metrics())

    assert decision["discovery_candidate"] == "recent_cohort_broad_deep_cap5"
    assert decision["confirmation"]["passed"]
    assert decision["official_strategy"] == "recent_cohort_broad_deep_cap5"

    rows[2]["confirmation_portfolio_sharpe"] = 0.1
    rows[1]["confirmation_portfolio_sharpe"] = 10.0
    decision = select_d23_candidate(rows, _d19_metrics())
    assert decision["selected_candidate"] == "recent_cohort_broad_deep_cap5"
    assert not decision["confirmation"]["passed"]
    assert decision["official_strategy"] == D19_OFFICIAL_ID


def test_d23_discovery_and_confirmation_use_strict_frozen_gates() -> None:
    rows = _selection_rows()
    rows[1]["discovery_closed_event_count"] = 237
    rows[2]["discovery_portfolio_max_drawdown"] = rows[0][
        "discovery_portfolio_max_drawdown"
    ]
    decision = select_d23_candidate(rows, _d19_metrics())
    assert decision["discovery_candidate"] is None

    baseline, candidate = _selection_rows()[:2]
    assert evaluate_confirmation(candidate, baseline)["passed"]
    candidate["confirmation_average_event_return"] = 0.0
    assert not evaluate_confirmation(candidate, baseline)["passed"]


def test_d23_requires_exact_candidates_and_every_final_gate() -> None:
    rows = _selection_rows()
    with pytest.raises(ValueError, match="frozen D23 candidates"):
        select_d23_candidate(rows[:-1], _d19_metrics())

    candidate = _candidate("recent_cohort_any_loss_cap5")
    confirmation = {"passed": True, "gates": {"example": True}}
    assert evaluate_d23_upgrade(candidate, _d19_metrics(), confirmation)["passed"]
    candidate["closed_event_count"] = 499
    assert not evaluate_d23_upgrade(candidate, _d19_metrics(), confirmation)["passed"]


def test_d23_audit_requires_candidates_baseline_and_decision() -> None:
    import pandas as pd

    rows = pd.DataFrame({"candidate_id": list(D23_VARIANTS)})
    decision = {
        "selected_candidate": "recent_cohort_broad_deep_cap5",
        "upgrade": {"passed": True},
    }
    assert build_audit(rows, True, decision)["passed"]
    assert not build_audit(rows.iloc[:-1], True, decision)["passed"]
    assert not build_audit(rows, False, decision)["passed"]


def test_d23_strategy_payload_freezes_d21_and_recent_cohort_rules() -> None:
    for variant, rule in D23_RULES.items():
        spec = strategy_for_d23_variant(variant)
        assert spec.portfolio is not None
        assert spec.portfolio.max_positions == 10
        payload = _candidate_strategy_payload(spec, variant)
        assert payload["d23_variant"] == variant
        assert payload["d23_recent_cohort_rule"] == rule
        assert payload["d23_risk_cap"] == 5
        assert payload["d23_recent_window_sessions"] == 10
    with pytest.raises(ValueError, match="unknown D23 variant"):
        strategy_for_d23_variant("unknown")


def test_d23_manifest_freezes_inputs_parameters_and_risk_audit() -> None:
    audit = {"passed": True, "decisions": {"official_strategy": D19_OFFICIAL_ID}}
    risk_audit = {
        "recent_cohort_any_loss_cap5": {
            "risk_active_days": 3,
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
        runtime_code_files={"research/strategy_one_d23.py": "code-hash"},
        risk_audit=risk_audit,
        audit=audit,
    )

    assert manifest["research_order"] == list(D23_VARIANTS)
    assert manifest["frozen_parameters"]["recent_cohort_rules"] == D23_RULES
    assert manifest["frozen_parameters"]["recent_window_sessions"] == 10
    assert manifest["frozen_parameters"]["risk_cap"] == 5
    assert manifest["inputs"]["d21_manifest_sha256"] == "d21-hash"
    assert manifest["risk_audit"] == risk_audit
    assert manifest["audit"] == audit
