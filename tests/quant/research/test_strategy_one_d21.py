from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest

from core.quant.research.strategy_one_d21 import (
    D21_VARIANTS,
    RANK_WEIGHTS,
    _baseline_parity,
    _candidate_strategy_payload,
    _d21_warmup_start,
    _manifest_payload,
    apply_ranking_variant,
    build_audit,
    build_rank_state,
    evaluate_d21_upgrade,
    portfolio_segment_metrics,
    select_candidate,
    strategy_for_variant,
)


class _TradeCalendar:
    def __init__(self, sessions: list[date]) -> None:
        self.sessions = sessions

    def load_trade_dates(self, start: date, end: date) -> list[date]:
        return [session for session in self.sessions if start <= session <= end]


def test_d21_warmup_reserves_twenty_prior_sessions(monkeypatch) -> None:
    sample_start = date(2024, 2, 1)
    prior = [sample_start - timedelta(days=offset) for offset in range(40, 0, -1)]
    repository = _TradeCalendar(prior)
    monkeypatch.setattr(
        "core.quant.research.strategy_one_d21._factor_warmup_start",
        lambda *_args: prior[-5],
    )

    actual = _d21_warmup_start(repository, object(), sample_start)

    assert actual == prior[-20]


def test_d21_warmup_keeps_an_earlier_factor_requirement(monkeypatch) -> None:
    sample_start = date(2024, 2, 1)
    prior = [sample_start - timedelta(days=offset) for offset in range(40, 0, -1)]
    repository = _TradeCalendar(prior)
    monkeypatch.setattr(
        "core.quant.research.strategy_one_d21._factor_warmup_start",
        lambda *_args: prior[-30],
    )

    actual = _d21_warmup_start(repository, object(), sample_start)

    assert actual == prior[-30]


def _rank_bars() -> pd.DataFrame:
    days = [date(2024, 1, 1) + timedelta(days=index) for index in range(20)]
    return pd.DataFrame({
        "ts_code": ["600000.SH"] * 20 + ["000001.SZ"] * 20,
        "trade_date": days * 2,
        "continuous_close": (
            [20.0 - index * 0.2 for index in range(20)]
            + [100.0 + index for index in range(20)]
        ),
        "volume_shares": (
            [float(index) for index in range(1, 21)]
            + [float(index) for index in range(101, 121)]
        ),
    })


def test_build_rank_state_is_stock_isolated_and_excludes_signal_volume() -> None:
    bars = _rank_bars()
    keys = bars.loc[[19, 39], ["ts_code", "trade_date"]]

    state = build_rank_state(bars, keys).set_index(["ts_code", "trade_date"])

    first = state.loc[("600000.SH", bars.iloc[19].trade_date)]
    second = state.loc[("000001.SZ", bars.iloc[39].trade_date)]
    assert first.ma5 < first.ma20
    assert second.ma5 > second.ma20
    assert first.prior_5d_volume_mean == pytest.approx(17.0)
    assert first.volume_ratio_5d == pytest.approx(20.0 / 17.0)
    assert second.prior_5d_volume_mean == pytest.approx(117.0)
    assert second.volume_ratio_5d == pytest.approx(120.0 / 117.0)


def test_build_rank_state_requires_twenty_closes_and_five_prior_volumes() -> None:
    bars = _rank_bars().iloc[:19].copy()
    keys = bars.loc[[4, 18], ["ts_code", "trade_date"]]

    state = build_rank_state(bars, keys).set_index("trade_date")

    early = state.loc[bars.iloc[4].trade_date]
    late = state.loc[bars.iloc[18].trade_date]
    assert pd.isna(early.ma20)
    assert pd.isna(early.prior_5d_volume_mean)
    assert pd.isna(late.ma20)
    assert pd.notna(late.prior_5d_volume_mean)


def test_build_rank_state_rejects_missing_columns() -> None:
    bars = _rank_bars()
    keys = bars.loc[[19], ["ts_code", "trade_date"]]

    with pytest.raises(ValueError, match="volume_shares"):
        build_rank_state(bars.drop(columns="volume_shares"), keys)
    with pytest.raises(ValueError, match="trade_date"):
        build_rank_state(bars, keys.drop(columns="trade_date"))


def _ranking_candidates() -> pd.DataFrame:
    return pd.DataFrame({
        "ts_code": ["a", "b", "c", "d", "e", "ignored"],
        "trade_date": [
            date(2024, 1, 2),
            date(2024, 1, 2),
            date(2024, 1, 2),
            date(2024, 1, 3),
            date(2024, 1, 3),
            date(2024, 1, 3),
        ],
        "entry_hit": [True, True, True, True, True, False],
        "rank_score": [10.0, 50.0, 90.0, 20.0, 80.0, 100.0],
    })


def _ranking_state() -> pd.DataFrame:
    return pd.DataFrame({
        "ts_code": ["a", "b", "c", "d", "e"],
        "trade_date": [
            date(2024, 1, 2),
            date(2024, 1, 2),
            date(2024, 1, 2),
            date(2024, 1, 3),
            date(2024, 1, 3),
        ],
        "ma5": [9.0, 9.5, 10.0, 9.0, 10.0],
        "ma20": [10.0, 10.0, 10.0, 10.0, 10.0],
        "prior_5d_volume_mean": [100.0] * 5,
        "volume_ratio_5d": [3.0, 2.0, 1.0, 1.0, 4.0],
    })


def test_d21_variants_and_weights_are_frozen() -> None:
    assert D21_VARIANTS == (
        "d19_baseline",
        "ma_depth_20",
        "ma_depth_40",
        "ma_depth_volume",
    )
    assert RANK_WEIGHTS == {
        "ma_depth_20": (0.80, 0.20, 0.00),
        "ma_depth_40": (0.60, 0.40, 0.00),
        "ma_depth_volume": (0.70, 0.20, 0.10),
    }


def test_apply_ranking_variant_uses_same_day_percentiles_and_keeps_hits() -> None:
    candidates = _ranking_candidates()

    ranked = apply_ranking_variant(candidates, _ranking_state(), "ma_depth_20")

    assert ranked.entry_hit.tolist() == candidates.entry_hit.tolist()
    scores = ranked.set_index("ts_code").rank_score
    assert scores["a"] == pytest.approx(0.80 / 3.0 + 0.20)
    assert scores["b"] == pytest.approx(2.0 / 3.0)
    assert scores["c"] == pytest.approx(0.80 + 0.20 / 3.0)
    assert scores["d"] == pytest.approx(0.50 * 0.80 + 1.00 * 0.20)
    assert scores["e"] == pytest.approx(1.00 * 0.80 + 0.50 * 0.20)
    assert scores["ignored"] == pytest.approx(100.0)


def test_apply_ranking_variant_averages_ties_within_each_day() -> None:
    candidates = _ranking_candidates().iloc[:3].copy()
    candidates["rank_score"] = [10.0, 10.0, 90.0]
    state = _ranking_state().iloc[:3].copy()
    state["ma5"] = [9.0, 9.0, 10.0]

    ranked = apply_ranking_variant(candidates, state, "ma_depth_40")

    scores = ranked.set_index("ts_code").rank_score
    tied_technical = (1.0 + 2.0) / 2.0 / 3.0
    tied_depth = (2.0 + 3.0) / 2.0 / 3.0
    tied_score = 0.60 * tied_technical + 0.40 * tied_depth
    assert scores["a"] == pytest.approx(tied_score)
    assert scores["b"] == pytest.approx(tied_score)
    assert scores["c"] == pytest.approx(0.60 + 0.40 / 3.0)


def test_apply_ranking_variant_keeps_baseline_exact_and_fails_closed() -> None:
    candidates = _ranking_candidates()

    baseline = apply_ranking_variant(candidates, _ranking_state(), "d19_baseline")
    missing = _ranking_state().loc[lambda frame: frame.ts_code.ne("a")]
    ranked = apply_ranking_variant(candidates, missing, "ma_depth_volume")

    pd.testing.assert_frame_equal(baseline, candidates)
    assert not ranked.loc[ranked.ts_code.eq("a"), "entry_hit"].item()
    assert ranked.loc[ranked.ts_code.eq("b"), "entry_hit"].item()


def test_apply_ranking_variant_rejects_missing_columns_and_unknown_variant() -> None:
    candidates = _ranking_candidates()
    state = _ranking_state()

    with pytest.raises(ValueError, match="rank_score"):
        apply_ranking_variant(
            candidates.drop(columns="rank_score"), state, "ma_depth_20"
        )
    with pytest.raises(ValueError, match="volume_ratio_5d"):
        apply_ranking_variant(
            candidates, state.drop(columns="volume_ratio_5d"), "ma_depth_volume"
        )
    with pytest.raises(ValueError, match="unknown D21 variant"):
        apply_ranking_variant(candidates, state, "unknown")


def test_d21_strategy_keeps_ten_slots_and_ten_percent_weight() -> None:
    for variant in D21_VARIANTS:
        spec = strategy_for_variant(variant)
        assert spec.portfolio is not None
        assert spec.portfolio.max_positions == 10
        assert spec.portfolio.target_weight == pytest.approx(0.10)


def test_portfolio_segment_metrics_include_daily_sharpe() -> None:
    equity = pd.DataFrame({
        "trade_date": pd.date_range("2024-01-02", periods=4, freq="B"),
        "equity": [100.0, 101.0, 100.0, 103.0],
    })

    metrics = portfolio_segment_metrics(
        equity,
        date(2024, 1, 1),
        date(2024, 12, 31),
    )

    returns = pd.Series([101.0 / 100.0 - 1.0, 100.0 / 101.0 - 1.0, 1.03 - 1.0])
    expected = returns.mean() / returns.std(ddof=1) * (252.0**0.5)
    assert metrics["portfolio_sharpe"] == pytest.approx(expected)
    assert metrics["portfolio_max_drawdown"] == pytest.approx(1.0 - 100.0 / 101.0)


def _baseline_metrics() -> dict[str, float]:
    return {
        "annualized_return": 0.1181667946,
        "max_drawdown": 0.2139125665,
        "sharpe": 0.7112364667,
        "profit_factor": 1.7155436108,
    }


def _passing_candidate() -> dict[str, float]:
    return {
        "annualized_return": 0.13,
        "max_drawdown": 0.18,
        "sharpe": 0.85,
        "profit_factor": 2.00,
        "closed_event_count": 560,
        "positive_years_2021_2026": 6,
        "oos_closed_event_count": 260,
        "discovery_average_event_return": 1.0,
        "confirmation_average_event_return": 1.0,
        "final_average_event_return": 1.0,
    }


def _selection_rows() -> list[dict[str, float | str]]:
    shared = {
        **_passing_candidate(),
        "discovery_event_profit_factor": 1.5,
        "discovery_closed_event_count": 230,
        "discovery_portfolio_annualized_return": 0.10,
        "discovery_portfolio_max_drawdown": 0.20,
        "confirmation_portfolio_annualized_return": 0.12,
        "confirmation_portfolio_sharpe": 0.80,
        "confirmation_event_profit_factor": 1.70,
        "confirmation_portfolio_max_drawdown": 0.18,
    }
    return [
        {"candidate_id": "d19_baseline", **shared},
        {
            "candidate_id": "ma_depth_20",
            **shared,
            "discovery_portfolio_sharpe": 0.90,
        },
        {
            "candidate_id": "ma_depth_40",
            **shared,
            "discovery_portfolio_sharpe": 0.80,
            "discovery_portfolio_annualized_return": 0.11,
        },
        {
            "candidate_id": "ma_depth_volume",
            **shared,
            "discovery_portfolio_sharpe": 0.70,
            "confirmation_portfolio_annualized_return": 0.13,
            "confirmation_portfolio_sharpe": 0.81,
            "confirmation_event_profit_factor": 1.71,
            "confirmation_portfolio_max_drawdown": 0.18,
        },
    ]


def test_select_candidate_uses_discovery_then_confirmation_only() -> None:
    rows = _selection_rows()

    decision = select_candidate(rows, _baseline_metrics())

    assert decision["stage_one_candidate"] == "ma_depth_20"
    assert decision["stage_two_evaluated"] is True
    assert decision["selected_candidate"] == "ma_depth_volume"
    assert decision["official_strategy"] == "ma_depth_volume"

    rows[2]["discovery_portfolio_sharpe"] = 1.0
    decision = select_candidate(rows, _baseline_metrics())
    assert decision["stage_one_candidate"] == "ma_depth_40"
    assert decision["stage_two_evaluated"] is False
    assert decision["selected_candidate"] == "ma_depth_40"


def test_select_candidate_keeps_depth20_when_volume_increment_is_not_strict() -> None:
    rows = _selection_rows()
    rows[3]["confirmation_portfolio_max_drawdown"] = 0.181

    decision = select_candidate(rows, _baseline_metrics())

    assert decision["stage_one_candidate"] == "ma_depth_20"
    assert decision["selected_candidate"] == "ma_depth_20"


def test_final_period_cannot_change_candidate_identity() -> None:
    rows = _selection_rows()
    rows[3]["final_average_event_return"] = -100.0

    decision = select_candidate(rows, _baseline_metrics())

    assert decision["selected_candidate"] == "ma_depth_volume"
    assert decision["official_strategy"] == "d19_baseline"
    assert decision["upgrade"]["gates"]["final_average_gt_zero"] is False


def test_select_candidate_falls_back_when_no_depth_candidate_is_eligible() -> None:
    rows = _selection_rows()
    rows[1]["discovery_closed_event_count"] = 199
    rows[2]["discovery_event_profit_factor"] = 1.0

    decision = select_candidate(rows, _baseline_metrics())

    assert decision["stage_one_candidate"] is None
    assert decision["selected_candidate"] == "d19_baseline"
    assert decision["official_strategy"] == "d19_baseline"


def test_d21_upgrade_requires_every_relative_and_absolute_gate() -> None:
    baseline = _baseline_metrics()
    assert evaluate_d21_upgrade(_passing_candidate(), baseline)["passed"] is True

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
        assert evaluate_d21_upgrade(candidate, baseline)["passed"] is False, field


def test_select_candidate_requires_each_frozen_candidate_exactly_once() -> None:
    rows = _selection_rows()

    with pytest.raises(ValueError, match="frozen D21 candidates"):
        select_candidate(rows[:-1], _baseline_metrics())
    with pytest.raises(ValueError, match="frozen D21 candidates"):
        select_candidate([*rows, rows[1]], _baseline_metrics())


def test_build_audit_requires_exact_candidates_baseline_and_decision() -> None:
    rows = pd.DataFrame({"candidate_id": list(D21_VARIANTS)})
    decision = {
        "selected_candidate": "ma_depth_20",
        "upgrade": {"passed": True},
    }

    assert build_audit(rows, True, decision)["passed"]
    assert not build_audit(rows.iloc[:-1], True, decision)["passed"]
    assert not build_audit(rows, False, decision)["passed"]


def test_baseline_parity_requires_all_seven_fields_to_match() -> None:
    expected = {
        **_baseline_metrics(),
        "closed_event_count": 596.0,
        "average_event_return": 2.175,
        "event_win_rate": 0.513,
    }

    passed, details = _baseline_parity(dict(expected), expected)
    assert passed
    assert len(details) == 7

    changed = dict(expected)
    changed["closed_event_count"] = 595.0
    passed, details = _baseline_parity(changed, expected)
    assert not passed
    assert details["closed_event_count"]["matches"] is False


def test_candidate_strategy_payload_records_frozen_rank_definition() -> None:
    baseline = _candidate_strategy_payload(
        strategy_for_variant("d19_baseline"),
        "d19_baseline",
    )
    volume = _candidate_strategy_payload(
        strategy_for_variant("ma_depth_volume"),
        "ma_depth_volume",
    )

    assert baseline["d21_rank_weights"] is None
    assert volume["d21_rank_weights"] == {
        "technical_pct": 0.70,
        "ma_depth_pct": 0.20,
        "volume_tail_pct": 0.10,
    }
    assert volume["d21_target_weight"] == pytest.approx(0.10)


def test_manifest_payload_freezes_runtime_inputs_and_selection_order() -> None:
    audit = {"passed": True, "decisions": {"official_strategy": "d19_baseline"}}

    manifest = _manifest_payload(
        start=date(2016, 1, 4),
        end=date(2026, 8, 27),
        database=Path("data/quant/quant.duckdb"),
        database_version="20260827",
        d19_manifest=Path("research/d19/manifest.json"),
        d19_manifest_sha256="d19-hash",
        candidate_cache=Path("data/cache.parquet"),
        candidate_cache_sha256="cache-hash",
        runtime_code_files={"research/strategy_one_d21.py": "code-hash"},
        audit=audit,
    )

    assert manifest["research_order"] == list(D21_VARIANTS)
    assert manifest["frozen_parameters"]["rank_weights"] == {
        key: list(value) for key, value in RANK_WEIGHTS.items()
    }
    assert manifest["frozen_parameters"]["selection_order"] == [
        "discovery_ma_depth",
        "confirmation_volume_increment_if_ma_depth_20",
        "full_period_promotion_audit",
    ]
    assert manifest["frozen_parameters"]["ranking_warmup_sessions"] == 20
    assert manifest["frozen_parameters"]["stop_loss_pct"] == pytest.approx(0.07)
    assert manifest["frozen_parameters"]["max_holding_days"] == 20
    assert manifest["inputs"]["candidate_cache_sha256"] == "cache-hash"
    assert manifest["audit"] == audit
