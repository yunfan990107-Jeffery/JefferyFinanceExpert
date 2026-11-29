from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest

from core.quant.contracts import OrderSide
from core.quant.engine.costs import CostModel
from core.quant.errors import QuantError
from core.quant.research.context_study import (
    HORIZONS,
    _add_benchmark_returns,
    _build_events,
    _build_validation_checks,
    _bootstrap_intervals,
    _source_mismatch_count,
    attach_context,
    fit_discovery_boundaries,
    period_for_signal_date,
    run_context_study,
)


def test_attach_context_uses_signal_date_for_market_and_industry_and_does_not_mutate() -> None:
    events = pd.DataFrame(
        {
            "event_id": ["A:2020-01-02"],
            "ts_code": ["000001.SZ"],
            "signal_date": [date(2020, 1, 2)],
            "entry_date": [date(2020, 1, 3)],
            "target_date": [date(2020, 1, 6)],
        }
    )
    original = events.copy(deep=True)
    market = pd.DataFrame(
        {
            "trade_date": [date(2020, 1, 2), date(2020, 1, 3)],
            "advancer_ratio": [0.2, 0.9],
            "market_index_ew": [1.0, 1.1],
            "data_signature": ["sig", "sig"],
            "feature_version": ["market.v1", "market.v1"],
        }
    )
    membership = pd.DataFrame(
        {
            "ts_code": ["000001.SZ", "000001.SZ"],
            "trade_date": [date(2020, 1, 2), date(2020, 1, 3)],
            "index_code": ["801010.SI", "801020.SI"],
        }
    )
    industry = pd.DataFrame(
        {
            "index_code": ["801010.SI", "801020.SI"],
            "trade_date": [date(2020, 1, 2), date(2020, 1, 3)],
            "industry_excess_return_20d": [0.03, 0.99],
            "data_signature": ["sig", "sig"],
            "feature_version": ["industry.sw_l1.v1", "industry.sw_l1.v1"],
        }
    )

    attached = attach_context(events, market, membership, industry)

    assert attached.loc[0, "advancer_ratio"] == pytest.approx(0.2)
    assert attached.loc[0, "index_code"] == "801010.SI"
    assert attached.loc[0, "industry_excess_return_20d"] == pytest.approx(0.03)
    pd.testing.assert_frame_equal(events, original)


def test_attach_context_rejects_duplicate_context_keys() -> None:
    events = pd.DataFrame(
        {"event_id": ["e"], "ts_code": ["000001.SZ"], "signal_date": [date(2020, 1, 2)]}
    )
    market = pd.DataFrame(
        {"trade_date": [date(2020, 1, 2), date(2020, 1, 2)], "advancer_ratio": [0.1, 0.2]}
    )
    membership = pd.DataFrame(
        {"ts_code": ["000001.SZ"], "trade_date": [date(2020, 1, 2)], "index_code": ["801010.SI"]}
    )
    industry = pd.DataFrame(
        {"index_code": ["801010.SI"], "trade_date": [date(2020, 1, 2)], "industry_excess_return_20d": [0.1]}
    )

    with pytest.raises(QuantError, match="duplicate"):
        attach_context(events, market, membership, industry)


def test_period_for_signal_date_has_fixed_non_overlapping_windows() -> None:
    assert period_for_signal_date(date(2016, 1, 1)) == "discovery"
    assert period_for_signal_date(date(2020, 12, 31)) == "discovery"
    assert period_for_signal_date(date(2021, 1, 1)) == "validation"
    assert period_for_signal_date(date(2023, 12, 31)) == "validation"
    assert period_for_signal_date(date(2024, 1, 1)) == "frozen_test"
    assert period_for_signal_date(date(2015, 12, 31)) == "out_of_range"


def test_discovery_boundaries_are_frozen_against_future_extremes() -> None:
    events = pd.DataFrame(
        {
            "event_id": [f"e{i}" for i in range(10)],
            "signal_date": [date(2019, 1, 1) + timedelta(days=i) for i in range(5)]
            + [date(2024, 1, 1) + timedelta(days=i) for i in range(5)],
            "advancer_ratio": [1, 2, 3, 4, 5, 1_000, 2_000, 3_000, 4_000, 5_000],
        }
    )

    assert fit_discovery_boundaries(events, "advancer_ratio") == pytest.approx((1.8, 2.6, 3.4, 4.2))


class TinyRepository:
    def __init__(self) -> None:
        self.start = date(2015, 12, 1)
        self.end = date(2024, 2, 28)

    def data_version(self) -> str:
        return "fixture-v1"

    def load_trade_dates(self, start: date, end: date) -> list[date]:
        return [d.date() for d in pd.bdate_range(start, end)]

    def load_standard_bars(self, start: date, end: date, ts_codes=None) -> pd.DataFrame:
        rows = []
        signal_days = [
            date(2018, 1, 2),
            date(2018, 2, 5),
            date(2018, 3, 12),
            date(2018, 4, 16),
            date(2018, 5, 21),
            date(2022, 1, 3),
            date(2022, 2, 7),
            date(2022, 3, 14),
            date(2022, 4, 18),
            date(2022, 5, 23),
            date(2024, 1, 2),
            date(2024, 2, 5),
        ]
        for ts_code in ["000001.SZ", "000002.SZ"]:
            price = 10.0 if ts_code == "000001.SZ" else 20.0
            for idx, day in enumerate(pd.bdate_range(start, end)):
                current = day.date()
                price = price * (1.001 + (0.0002 if current in signal_days else 0))
                rows.append(
                    {
                        "ts_code": ts_code,
                        "trade_date": current,
                        "open": price,
                        "high": price * 1.02,
                        "low": price * 0.98,
                        "close": price * 1.005,
                        "pre_close": price * 0.999,
                        "volume_shares": 1_000_000 + idx,
                        "amount_yuan": (1_000_000 + idx) * price,
                        "adj_factor": 1.0,
                        "continuous_open": price,
                        "continuous_high": price * 1.02,
                        "continuous_low": price * 0.98,
                        "continuous_close": price * 1.005,
                        "up_limit": price * 1.1,
                        "down_limit": price * 0.9,
                        "limit_status": None,
                        "is_suspended": False,
                        "is_st_approx": False,
                        "is_tradable": True,
                        "is_entry_eligible": True,
                        "signal_flag": current in signal_days,
                        "signal_score": float(idx),
                    }
                )
        return pd.DataFrame(rows)

    def load_market_states(self, start: date, end: date, version: str) -> pd.DataFrame:
        dates = [d.date() for d in pd.bdate_range(start, end)]
        return pd.DataFrame(
            {
                "trade_date": dates,
                "feature_version": version,
                "data_signature": "ctx-sig",
                "member_count": [200] * len(dates),
                "advancer_ratio": [0.1 + (i % 10) / 20 for i in range(len(dates))],
                "amount_ratio_5d_20d": [0.8 + (i % 10) / 10 for i in range(len(dates))],
                "large_decline_ratio": [(i % 10) / 30 for i in range(len(dates))],
                "market_return_20d_ew": [
                    None if d.date() <= date(2020, 12, 31) else 0.01
                    for d in pd.bdate_range(start, end)
                ],
                "market_index_ew": [1.0 + i * 0.001 for i in range(len(dates))],
            }
        )

    def load_industry_membership(self, start: date, end: date) -> pd.DataFrame:
        rows = []
        for ts_code, index_code in [("000001.SZ", "801010.SI"), ("000002.SZ", "801020.SI")]:
            for day in pd.bdate_range(start, end):
                rows.append({"ts_code": ts_code, "trade_date": day.date(), "index_code": index_code})
        return pd.DataFrame(rows)

    def load_industry_states(self, start: date, end: date, version: str) -> pd.DataFrame:
        rows = []
        for day_index, day in enumerate(pd.bdate_range(start, end)):
            for industry_index, index_code in enumerate(["801010.SI", "801020.SI"]):
                rows.append(
                    {
                        "index_code": index_code,
                        "trade_date": day.date(),
                        "feature_version": version,
                        "data_signature": "ctx-sig",
                        "member_count": 20,
                        "industry_excess_return_20d": 0.01 * ((day_index + industry_index) % 10),
                        "industry_above_ma20_ratio": 0.2 + 0.05 * ((day_index + industry_index) % 10),
                        "positive_excess_days_10d": float((day_index + industry_index) % 10),
                    }
                )
        return pd.DataFrame(rows)


def install_strategy_signal_frame(monkeypatch) -> None:
    import core.quant.research.context_study as module

    def fake_build_signal_frame(spec, bars, cache_dir=None):
        return pd.DataFrame(
            {
                "ts_code": bars["ts_code"],
                "trade_date": bars["trade_date"],
                "price_volume.double_up_five.v1.hit": bars["signal_flag"].fillna(False).astype(bool),
                "price_volume.double_up_five.v1.score_0_100": bars["signal_score"],
            }
        )

    monkeypatch.setattr(module, "build_signal_frame", fake_build_signal_frame)


class CorporateActionRepository(TinyRepository):
    def load_standard_bars(self, start: date, end: date, ts_codes=None) -> pd.DataFrame:
        frame = super().load_standard_bars(start, end, ts_codes)
        multiplier = frame["ts_code"].map({"000001.SZ": 200.0, "000002.SZ": 1.0}).astype(float)
        for column in ("open", "high", "low", "close"):
            frame[f"continuous_{column}"] = frame[column] * multiplier
        return frame


class HighPricedRepository(TinyRepository):
    def load_standard_bars(self, start: date, end: date, ts_codes=None) -> pd.DataFrame:
        frame = super().load_standard_bars(start, end, ts_codes)
        high_priced = frame["ts_code"].eq("000001.SZ")
        frame.loc[high_priced, "open"] = 2000.0
        frame.loc[high_priced, "high"] = 2020.0
        frame.loc[high_priced, "low"] = 1980.0
        frame.loc[high_priced, "close"] = 2010.0
        return frame


def test_benchmark_uses_entry_open_to_target_close_not_signal_to_entry_move() -> None:
    events = pd.DataFrame(
        {
            "event_id": ["e1"],
            "signal_date": [date(2020, 1, 2)],
            "entry_date": [date(2020, 1, 3)],
            "target_date": [date(2020, 1, 6)],
            "market_intraday_return_ew": [0.25],
        }
    )
    market = pd.DataFrame(
        {
            "trade_date": [date(2020, 1, 2), date(2020, 1, 3), date(2020, 1, 6)],
            "market_index_ew": [1.0, 2.0, 2.5],
        }
    )

    result = _add_benchmark_returns(events, market)

    # entry close index=2.0, entry intraday +25%, so entry open index=1.6.
    # The signal->entry overnight jump from 1.0 to entry open must not be in the benchmark.
    assert result.loc[0, "benchmark_return_pct"] == pytest.approx((2.5 / 1.6 - 1.0) * 100)


def test_source_match_allows_both_sides_missing_for_rolling_windows() -> None:
    left = pd.Series([None, 1.0, 2.0, None])
    right = pd.Series([None, 1.0, 3.0, 4.0])

    assert _source_mismatch_count(left, right) == 2


def test_context_bootstrap_reports_q5_minus_q1_daily_mean_difference() -> None:
    events = pd.DataFrame(
        {
            "signal_date": [
                date(2018, 1, 2),
                date(2018, 1, 2),
                date(2018, 1, 2),
                date(2018, 1, 3),
                date(2018, 1, 3),
                date(2018, 1, 3),
            ],
            "period": ["discovery"] * 6,
            "horizon": [20] * 6,
            "feature": [0.0, 0.0, 100.0, 0.0, 100.0, 100.0],
            "return_pct": [1.0, 3.0, 5.0, 2.0, 6.0, 8.0],
        }
    )

    result = _bootstrap_intervals(
        events,
        ["feature"],
        {"feature": (25.0, 50.0, 75.0, 90.0)},
        samples=100,
        seed=7,
    )

    discovery = result[result["period"].eq("discovery")].iloc[0]
    assert discovery["estimate"] == pytest.approx(4.0)


def test_build_events_uses_raw_prices_for_lots_and_fees_when_continuous_price_is_high(monkeypatch) -> None:
    install_strategy_signal_frame(monkeypatch)

    events, _audit = _build_events(
        CorporateActionRepository(),
        Path("config/quant/strategies/double_up_five_only_v1.json"),
        date(2018, 1, 1),
        date(2018, 2, 28),
        cache_dir=None,
    )

    first = events.sort_values(["event_id", "horizon"]).iloc[0]
    assert first["raw_entry_open"] == pytest.approx(first["entry_price"] / 200.0)
    assert first["quantity"] >= 100
    assert first["quantity"] == int((100_000.0 / first["raw_entry_open"]) // 100) * 100
    assert (events["return_pct"] < events["gross_return_pct"]).all()


def test_build_events_discards_unused_bar_columns_before_forward_labels(monkeypatch) -> None:
    import core.quant.research.context_study as module

    install_strategy_signal_frame(monkeypatch)
    original = module.build_forward_events
    captured: dict[str, set[str]] = {}

    def capture_columns(bars, **kwargs):
        captured["columns"] = set(bars.columns)
        return original(bars, **kwargs)

    monkeypatch.setattr(module, "build_forward_events", capture_columns)

    _build_events(
        TinyRepository(),
        Path("config/quant/strategies/double_up_five_only_v1.json"),
        date(2018, 1, 1),
        date(2018, 2, 28),
        cache_dir=None,
    )

    assert captured["columns"] == {
        "ts_code",
        "trade_date",
        "open",
        "close",
        "continuous_open",
        "continuous_high",
        "continuous_low",
        "continuous_close",
        "is_tradable",
        "is_entry_eligible",
        "__context_study_signal__",
        "__context_study_score__",
    }


def test_build_events_uses_raw_target_close_for_sell_fees_when_close_bases_differ(monkeypatch) -> None:
    install_strategy_signal_frame(monkeypatch)

    events, _audit = _build_events(
        CorporateActionRepository(),
        Path("config/quant/strategies/double_up_five_only_v1.json"),
        date(2018, 1, 1),
        date(2018, 2, 28),
        cache_dir=None,
    )

    first = events.sort_values(["event_id", "horizon"]).iloc[0]
    assert first["raw_target_close"] != pytest.approx(first["target_close"])
    raw_entry_notional = first["raw_entry_open"] * first["quantity"]
    cost_model = CostModel.load_defaults()
    buy_fees = cost_model.costs(OrderSide.BUY, first["raw_entry_open"], first["quantity"]).total
    sell_fees = cost_model.costs(OrderSide.SELL, first["raw_target_close"], first["quantity"]).total
    gross_exit_cash = raw_entry_notional * (1.0 + first["gross_return_pct"] / 100.0)
    expected_net = (gross_exit_cash - sell_fees) / (raw_entry_notional + buy_fees) - 1.0
    assert first["return_pct"] == pytest.approx(expected_net * 100.0)


def test_build_events_keeps_high_priced_stock_with_minimum_one_lot(monkeypatch) -> None:
    install_strategy_signal_frame(monkeypatch)

    events, audit = _build_events(
        HighPricedRepository(),
        Path("config/quant/strategies/double_up_five_only_v1.json"),
        date(2018, 1, 1),
        date(2018, 2, 28),
        cache_dir=None,
    )

    high_priced = events[events["ts_code"].eq("000001.SZ")].sort_values(["event_id", "horizon"])
    ordinary = events[events["ts_code"].eq("000002.SZ")].sort_values(["event_id", "horizon"])
    first = high_priced.iloc[0]
    assert first["raw_entry_open"] == pytest.approx(2000.0)
    assert first["quantity"] == 100
    assert first["entry_notional"] == pytest.approx(200_000.0)
    assert first["target_notional_exceeded"] is True
    assert first["return_pct"] < first["gross_return_pct"]
    assert ordinary.iloc[0]["target_notional_exceeded"] is False
    assert audit["target_notional_exceeded_count"] == int(events["target_notional_exceeded"].sum())
    assert audit["position_sizing"]["basis"] == "target_notional"
    assert audit["position_sizing"]["minimum_one_lot"] is True


def test_build_events_rejects_missing_raw_entry_or_target_prices(monkeypatch) -> None:
    install_strategy_signal_frame(monkeypatch)

    class MissingRawPriceRepository(CorporateActionRepository):
        def load_standard_bars(self, start: date, end: date, ts_codes=None) -> pd.DataFrame:
            frame = super().load_standard_bars(start, end, ts_codes)
            frame.loc[
                frame["ts_code"].eq("000001.SZ") & frame["trade_date"].eq(date(2018, 1, 3)),
                "open",
            ] = None
            return frame

    with pytest.raises(QuantError, match="raw_entry_open"):
        _build_events(
            MissingRawPriceRepository(),
            Path("config/quant/strategies/double_up_five_only_v1.json"),
            date(2018, 1, 1),
            date(2018, 2, 28),
            cache_dir=None,
        )


def test_run_context_study_writes_required_artifacts_and_audits_fixed_cohort(
    tmp_path: Path, monkeypatch
) -> None:
    install_strategy_signal_frame(monkeypatch)
    output = tmp_path / "study"

    result = run_context_study(
        TinyRepository(),
        strategy_path=Path("config/quant/strategies/double_up_five_only_v1.json"),
        start=date(2018, 1, 1),
        end=date(2024, 2, 28),
        output=output,
        bootstrap_samples=20,
        seed=7,
    )

    expected = {
        "run_manifest.json",
        "feature_catalog.csv",
        "market_feature_quintiles.csv",
        "industry_feature_quintiles.csv",
        "interaction_matrix.csv",
        "yearly_stability.csv",
        "bootstrap_intervals.csv",
        "selected_examples.md",
        "VALIDATION.md",
        "README.md",
    }
    assert expected.issubset({path.name for path in output.iterdir()})
    readme = (output / "README.md").read_text(encoding="utf-8")
    assert "探索期+验证期初筛候选（不等于生产规则）" in readme
    manifest = json.loads((output / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest["horizons"] == list(HORIZONS)
    assert manifest["primary_price_basis"] == "next_open"
    assert manifest["cooldown_trading_days"] == 20
    assert manifest["bootstrap"]["samples"] == 20
    assert manifest["bootstrap"]["requested_block_length"] == 20
    bootstrap = pd.read_csv(output / "bootstrap_intervals.csv")
    assert manifest["bootstrap"]["effective_block_lengths"] == sorted(
        bootstrap["block_length"].dropna().astype(int).unique().tolist()
    )
    assert manifest["context"]["data_signature"] == "ctx-sig"
    assert manifest["audit"]["independent_event_count"] == manifest["audit"]["cohort_h20_complete_count"]
    assert manifest["costs"]["notional"] == 100000
    assert manifest["position_sizing"] == {
        "basis": "target_notional",
        "target_notional": 100000,
        "minimum_one_lot": True,
        "target_notional_exceeded_count": 0,
    }
    assert "market_return_20d_ew" in manifest["attempted_features"]
    failed_feature = manifest["feature_results"]["market_return_20d_ew"]
    assert failed_feature["family"] == "market"
    assert failed_feature["passed"] is False
    assert "insufficient discovery" in failed_feature["failed_reason"]
    assert "market_return_20d_ew" not in manifest["discovery_fitted_boundaries"]
    assert result["status"] == "done"

    interactions = pd.read_csv(output / "interaction_matrix.csv")
    assert set(interactions["interaction_name"]) == {
        "market_breadth_x_industry_relative_momentum",
        "market_liquidity_x_industry_internal_breadth",
        "market_risk_x_industry_persistence",
    }
    assert len(set(interactions["interaction_name"])) == 3

    assert not (output / "events.csv").exists()
    assert result["event_count"] > 0
    validation_text = (output / "VALIDATION.md").read_text(encoding="utf-8")
    assert "- [FAIL]" not in validation_text
    assert "entry_date strictly after signal_date" in validation_text


def test_run_context_study_rejects_non_empty_output(tmp_path: Path) -> None:
    output = tmp_path / "study"
    output.mkdir()
    (output / "old.txt").write_text("old", encoding="utf-8")

    with pytest.raises(QuantError, match="non-empty"):
        run_context_study(
            TinyRepository(),
            strategy_path=Path("config/quant/strategies/double_up_five_only_v1.json"),
            start=date(2018, 1, 1),
            end=date(2024, 2, 28),
            output=output,
            bootstrap_samples=5,
        )


def test_missing_market_context_fails_validation_and_does_not_publish(
    tmp_path: Path, monkeypatch
) -> None:
    install_strategy_signal_frame(monkeypatch)

    class MissingMarketRepository(TinyRepository):
        def load_market_states(self, start: date, end: date, version: str) -> pd.DataFrame:
            frame = super().load_market_states(start, end, version)
            return frame[frame["trade_date"] != date(2018, 1, 2)].reset_index(drop=True)

    output = tmp_path / "study"
    with pytest.raises(QuantError, match="validation failed"):
        run_context_study(
            MissingMarketRepository(),
            strategy_path=Path("config/quant/strategies/double_up_five_only_v1.json"),
            start=date(2018, 1, 1),
            end=date(2024, 2, 28),
            output=output,
            bootstrap_samples=5,
        )
    assert not output.exists()


def test_missing_membership_is_published_with_audit_instead_of_forward_filling(
    tmp_path: Path, monkeypatch
) -> None:
    install_strategy_signal_frame(monkeypatch)

    class MissingMembershipRepository(TinyRepository):
        def load_industry_membership(self, start: date, end: date) -> pd.DataFrame:
            frame = super().load_industry_membership(start, end)
            mask = ~(
                frame["ts_code"].eq("000001.SZ")
                & frame["trade_date"].eq(date(2018, 1, 2))
            )
            return frame[mask].reset_index(drop=True)

    output = tmp_path / "study"
    result = run_context_study(
        MissingMembershipRepository(),
        strategy_path=Path("config/quant/strategies/double_up_five_only_v1.json"),
        start=date(2018, 1, 1),
        end=date(2024, 2, 28),
        output=output,
        bootstrap_samples=5,
    )

    assert output.exists()
    assert result["event_count"] > 0
    manifest = json.loads((output / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest["audit"]["missing_membership_rows"] == len(HORIZONS)
    assert manifest["audit"]["missing_membership_event_count"] == 1
    validation = (output / "VALIDATION.md").read_text(encoding="utf-8")
    assert "membership coverage" in validation
    assert "missing_index_code_rows=6" in validation


def test_missing_industry_state_for_known_membership_fails_validation_and_does_not_publish(
    tmp_path: Path, monkeypatch
) -> None:
    install_strategy_signal_frame(monkeypatch)

    class MissingIndustryStateRepository(TinyRepository):
        def load_industry_states(self, start: date, end: date, version: str) -> pd.DataFrame:
            frame = super().load_industry_states(start, end, version)
            mask = ~(
                frame["index_code"].eq("801010.SI")
                & frame["trade_date"].eq(date(2018, 1, 2))
            )
            return frame[mask].reset_index(drop=True)

    output = tmp_path / "study"
    with pytest.raises(QuantError, match="validation failed"):
        run_context_study(
            MissingIndustryStateRepository(),
            strategy_path=Path("config/quant/strategies/double_up_five_only_v1.json"),
            start=date(2018, 1, 1),
            end=date(2024, 2, 28),
            output=output,
            bootstrap_samples=5,
        )
    assert not output.exists()


def test_signal_flag_fallback_is_not_allowed_when_strategy_has_no_signals(tmp_path: Path, monkeypatch) -> None:
    import core.quant.research.context_study as module

    def no_signal_frame(spec, bars, cache_dir=None):
        return pd.DataFrame(
            {
                "ts_code": bars["ts_code"],
                "trade_date": bars["trade_date"],
                "price_volume.double_up_five.v1.hit": False,
                "price_volume.double_up_five.v1.score_0_100": 0.0,
            }
        )

    monkeypatch.setattr(module, "build_signal_frame", no_signal_frame)

    with pytest.raises(QuantError, match="no complete forward events"):
        run_context_study(
            TinyRepository(),
            strategy_path=Path("config/quant/strategies/double_up_five_only_v1.json"),
            start=date(2018, 1, 1),
            end=date(2024, 2, 28),
            output=tmp_path / "study",
            bootstrap_samples=5,
        )


def test_validation_checks_compute_signal_timing_and_horizon_failures() -> None:
    events = pd.DataFrame(
        {
            "event_id": ["e1", "e1"],
            "ts_code": ["000001.SZ", "000001.SZ"],
            "signal_date": [date(2020, 1, 2), date(2020, 1, 2)],
            "entry_date": [date(2020, 1, 2), date(2020, 1, 3)],
            "target_date": [date(2020, 1, 3), date(2020, 1, 6)],
            "price_basis": ["next_open", "next_open"],
            "horizon": [1, 20],
            "stock_trade_position": [10, 10],
            "advancer_ratio": [0.2, 0.2],
            "industry_excess_return_20d": [0.1, 0.1],
            "benchmark_return_pct": [0.1, 0.2],
            "period": ["discovery", "discovery"],
        }
    )
    market = pd.DataFrame(
        {
            "trade_date": [date(2020, 1, 2)],
            "advancer_ratio": [0.2],
            "market_index_ew": [1.0],
            "data_signature": ["sig"],
        }
    )
    membership = pd.DataFrame(
        {"ts_code": ["000001.SZ"], "trade_date": [date(2020, 1, 2)], "index_code": ["801010.SI"]}
    )
    industry = pd.DataFrame(
        {
            "index_code": ["801010.SI"],
            "trade_date": [date(2020, 1, 2)],
            "industry_excess_return_20d": [0.1],
            "data_signature": ["sig"],
        }
    )

    checks = _build_validation_checks(
        events,
        market,
        membership,
        industry,
        {"advancer_ratio": (0.1, 0.2, 0.3, 0.4)},
        ["advancer_ratio"],
        ["industry_excess_return_20d"],
        expected_files_exist=True,
    )

    by_name = {check["name"]: check for check in checks}
    assert by_name["entry_date strictly after signal_date and next_open basis"]["ok"] is False
    assert by_name["each event_id has every requested horizon"]["ok"] is False


def test_run_context_study_validation_failure_does_not_publish_output(tmp_path: Path, monkeypatch) -> None:
    import core.quant.research.context_study as module

    def bad_build_events(repository, strategy_path, start, end, cache_dir):
        events = pd.DataFrame(
            {
                "event_id": ["e1"] * len(HORIZONS),
                "ts_code": ["000001.SZ"] * len(HORIZONS),
                "signal_date": [date(2018, 1, 2)] * len(HORIZONS),
                "entry_date": [date(2018, 1, 2)] * len(HORIZONS),
                "target_date": [date(2018, 1, 3)] * len(HORIZONS),
                "price_basis": ["next_open"] * len(HORIZONS),
                "horizon": list(HORIZONS),
                "stock_trade_position": [10] * len(HORIZONS),
                "entry_price": [10.0] * len(HORIZONS),
                "target_close": [10.1] * len(HORIZONS),
                "return_pct": [1.0] * len(HORIZONS),
                "gross_return_pct": [1.1] * len(HORIZONS),
                "mfe_pct": [2.0] * len(HORIZONS),
                "mae_pct": [-1.0] * len(HORIZONS),
                "market_intraday_return_ew": [0.01] * len(HORIZONS),
            }
        )
        return events, {
            "raw_signal_count": 1,
            "h20_complete_count": 1,
            "cohort_h20_complete_count": 1,
            "independent_event_count": 1,
        }

    monkeypatch.setattr(module, "_build_events", bad_build_events)
    output = tmp_path / "study"

    with pytest.raises(QuantError, match="validation failed"):
        run_context_study(
            TinyRepository(),
            strategy_path=Path("config/quant/strategies/double_up_five_only_v1.json"),
            start=date(2018, 1, 1),
            end=date(2024, 2, 28),
            output=output,
            bootstrap_samples=5,
        )

    assert not output.exists()
