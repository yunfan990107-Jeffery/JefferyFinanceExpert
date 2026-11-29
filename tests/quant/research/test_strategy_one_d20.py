from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import pytest

from core.quant.research.strategy_one_d20 import (
    D20_VARIANTS,
    _d20_warmup_start,
    apply_entry_variant,
    build_audit,
    build_entry_ma_state,
    evaluate_d20_upgrade,
    select_official,
    strategy_for_variant,
)


class _TradeCalendar:
    def __init__(self, sessions: list[date]) -> None:
        self.sessions = sessions

    def load_trade_dates(self, start: date, end: date) -> list[date]:
        return [session for session in self.sessions if start <= session <= end]


def test_d20_warmup_reserves_twenty_prior_sessions(monkeypatch) -> None:
    sample_start = date(2024, 2, 1)
    prior = [sample_start - timedelta(days=offset) for offset in range(40, 0, -1)]
    repository = _TradeCalendar(prior)
    factor_warmup = prior[-5]
    monkeypatch.setattr(
        "core.quant.research.strategy_one_d20._factor_warmup_start",
        lambda *_args: factor_warmup,
    )

    actual = _d20_warmup_start(repository, object(), sample_start)

    assert actual == prior[-20]


def test_d20_warmup_keeps_an_earlier_factor_requirement(monkeypatch) -> None:
    sample_start = date(2024, 2, 1)
    prior = [sample_start - timedelta(days=offset) for offset in range(40, 0, -1)]
    repository = _TradeCalendar(prior)
    factor_warmup = prior[-30]
    monkeypatch.setattr(
        "core.quant.research.strategy_one_d20._factor_warmup_start",
        lambda *_args: factor_warmup,
    )

    actual = _d20_warmup_start(repository, object(), sample_start)

    assert actual == factor_warmup


def _bars() -> pd.DataFrame:
    days = [date(2024, 1, 1) + timedelta(days=index) for index in range(20)]
    return pd.DataFrame({
        "ts_code": ["600000.SH"] * 20 + ["000001.SZ"] * 20,
        "trade_date": days * 2,
        "continuous_close": (
            [20.0 - index * 0.2 for index in range(20)]
            + [100.0 + index for index in range(20)]
        ),
    })


def test_build_entry_ma_state_is_isolated_by_stock_and_requires_warmup() -> None:
    bars = _bars()
    keys = bars.loc[[18, 19, 38, 39], ["ts_code", "trade_date"]]

    result = build_entry_ma_state(bars, keys).set_index(["ts_code", "trade_date"])

    assert pd.isna(result.loc[("600000.SH", bars.iloc[18].trade_date), "ma20"])
    assert pd.isna(result.loc[("000001.SZ", bars.iloc[38].trade_date), "ma20"])
    assert (
        result.loc[("600000.SH", bars.iloc[19].trade_date), "ma5"]
        < result.loc[("600000.SH", bars.iloc[19].trade_date), "ma20"]
    )
    assert (
        result.loc[("000001.SZ", bars.iloc[39].trade_date), "ma5"]
        > result.loc[("000001.SZ", bars.iloc[39].trade_date), "ma20"]
    )


def _candidate_frame() -> pd.DataFrame:
    return pd.DataFrame({
        "ts_code": ["a", "b", "c"],
        "trade_date": [date(2024, 1, 2)] * 3,
        "entry_hit": [True, True, True],
        "rank_score": [3.0, 2.0, 1.0],
    })


def _ma_state() -> pd.DataFrame:
    return pd.DataFrame({
        "ts_code": ["a", "b", "c"],
        "trade_date": [date(2024, 1, 2)] * 3,
        "ma5": [9.9, 10.0, 10.1],
        "ma20": [10.0, 10.0, 10.0],
    })


def test_apply_entry_variant_requires_strict_death_cross() -> None:
    baseline = apply_entry_variant(_candidate_frame(), _ma_state(), "d19_baseline")
    full = apply_entry_variant(
        _candidate_frame(), _ma_state(), "death_cross_full_weight"
    )
    buffered = apply_entry_variant(
        _candidate_frame(), _ma_state(), "death_cross_cash_buffer"
    )

    assert baseline.entry_hit.tolist() == [True, True, True]
    assert full.entry_hit.tolist() == [True, False, False]
    assert buffered.entry_hit.tolist() == [True, False, False]
    assert full.rank_score.tolist() == [3.0, 2.0, 1.0]


def test_apply_entry_variant_rejects_missing_state_and_unknown_variant() -> None:
    with pytest.raises(ValueError, match="ma20"):
        apply_entry_variant(
            _candidate_frame(),
            _ma_state().drop(columns="ma20"),
            "death_cross_full_weight",
        )
    with pytest.raises(ValueError, match="unknown D20 variant"):
        apply_entry_variant(_candidate_frame(), _ma_state(), "unknown")


def test_d20_variants_are_exactly_frozen() -> None:
    assert D20_VARIANTS == (
        "d19_baseline",
        "death_cross_full_weight",
        "death_cross_cash_buffer",
    )


def test_d20_strategy_keeps_ten_slots_and_changes_only_cash_buffer_weight() -> None:
    baseline = strategy_for_variant("d19_baseline")
    full = strategy_for_variant("death_cross_full_weight")
    buffered = strategy_for_variant("death_cross_cash_buffer")

    assert baseline.portfolio is not None
    assert full.portfolio is not None
    assert buffered.portfolio is not None
    assert baseline.portfolio.max_positions == full.portfolio.max_positions == 10
    assert buffered.portfolio.max_positions == 10
    assert baseline.portfolio.target_weight == pytest.approx(0.10)
    assert full.portfolio.target_weight == pytest.approx(0.10)
    assert buffered.portfolio.target_weight == pytest.approx(0.08)


def _baseline_metrics() -> dict[str, float]:
    return {
        "annualized_return": 0.1181667946,
        "max_drawdown": 0.2139125665,
        "sharpe": 0.7112364667,
        "profit_factor": 1.7155436108,
    }


def _passing_candidate() -> dict[str, float]:
    return {
        "annualized_return": 0.123,
        "max_drawdown": 0.183,
        "sharpe": 0.847,
        "profit_factor": 2.00,
        "closed_event_count": 598,
        "positive_years_2021_2026": 6,
        "oos_closed_event_count": 250,
        "discovery_average_event_return": 1.0,
        "confirmation_average_event_return": 1.0,
        "final_average_event_return": 1.0,
    }


def test_d20_upgrade_requires_every_relative_and_absolute_gate() -> None:
    baseline = _baseline_metrics()
    assert evaluate_d20_upgrade(_passing_candidate(), baseline)["passed"] is True

    failures = {
        "annualized_return": baseline["annualized_return"],
        "max_drawdown": baseline["max_drawdown"],
        "sharpe": baseline["sharpe"],
        "profit_factor": baseline["profit_factor"],
        "closed_event_count": 499,
        "positive_years_2021_2026": 4,
        "oos_closed_event_count": 99,
        "discovery_average_event_return": 0.0,
        "confirmation_average_event_return": 0.0,
        "final_average_event_return": 0.0,
    }
    for field, value in failures.items():
        candidate = _passing_candidate()
        candidate[field] = value
        assert evaluate_d20_upgrade(candidate, baseline)["passed"] is False, field


def test_select_official_promotes_only_cash_buffer_candidate() -> None:
    baseline = {"candidate_id": "d19_baseline", **_baseline_metrics()}
    full = {
        "candidate_id": "death_cross_full_weight",
        **_passing_candidate(),
    }
    buffered = {
        "candidate_id": "death_cross_cash_buffer",
        **_passing_candidate(),
    }

    promoted = select_official([baseline, full, buffered], baseline)
    assert promoted["official_strategy"] == "death_cross_cash_buffer"
    assert promoted["upgrade"]["passed"] is True

    buffered["max_drawdown"] = baseline["max_drawdown"]
    retained = select_official([baseline, full, buffered], baseline)
    assert retained["official_strategy"] == "d19_baseline"
    assert retained["upgrade"]["passed"] is False


def test_select_official_requires_each_frozen_candidate_exactly_once() -> None:
    baseline = {"candidate_id": "d19_baseline", **_baseline_metrics()}
    buffered = {
        "candidate_id": "death_cross_cash_buffer",
        **_passing_candidate(),
    }
    with pytest.raises(ValueError, match="frozen D20 candidates"):
        select_official([baseline, buffered], baseline)
    with pytest.raises(ValueError, match="frozen D20 candidates"):
        select_official([baseline, baseline, buffered], baseline)


def test_audit_requires_exact_candidate_set_and_baseline_reproduction() -> None:
    rows = pd.DataFrame({"candidate_id": list(D20_VARIANTS)})
    decision = {"upgrade": {"passed": True}}

    assert build_audit(rows, baseline_reproduced=True, decision=decision)["passed"]
    assert not build_audit(
        rows.iloc[:-1], baseline_reproduced=True, decision=decision
    )["passed"]
    assert not build_audit(
        rows, baseline_reproduced=False, decision=decision
    )["passed"]
