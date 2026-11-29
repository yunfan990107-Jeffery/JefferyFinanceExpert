from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pandas as pd
import pytest

from core.quant.config import QuantSettings
from core.quant.context.builder import ContextBuilder
from core.quant.context.models import MarketContextSpec
from core.quant.errors import QuantError
from core.quant.service import QuantService


class FakeRepository:
    def __init__(self) -> None:
        self.version = "dv-1"
        self.codes = ["600001.SH", "600000.SH"]
        self.bars = pd.DataFrame(
            [
                _bar("600000.SH", date(2026, 1, 5), close=10.0),
                _bar("600001.SH", date(2026, 1, 5), close=11.0),
                _bar("600000.SH", date(2026, 1, 6), close=12.0),
            ]
        )
        self.membership = pd.DataFrame(
            [
                {
                    "ts_code": "600000.SH",
                    "trade_date": date(2026, 1, 5),
                    "index_code": "801010.SI",
                },
                {
                    "ts_code": "600001.SH",
                    "trade_date": date(2026, 1, 5),
                    "index_code": "801020.SI",
                },
                {
                    "ts_code": "600000.SH",
                    "trade_date": date(2026, 1, 6),
                    "index_code": "801010.SI",
                },
            ]
        )
        self.market_cache = pd.DataFrame()
        self.industry_cache = pd.DataFrame()
        self.saved_market: list[pd.DataFrame] = []
        self.saved_industry: list[pd.DataFrame] = []
        self.load_context_calls: list[tuple] = []

    def data_version(self) -> str:
        return self.version

    def mainboard_security_codes(self) -> list[str]:
        return list(self.codes)

    def load_context_bars(self, start, end, ts_codes=None):
        self.load_context_calls.append((start, end, tuple(ts_codes or ())))
        return self.bars.copy(deep=True)

    def load_industry_membership(self, start, end):
        return self.membership.copy(deep=True)

    def load_market_states(self, start, end, version):
        return self.market_cache.copy(deep=True)

    def load_industry_states(self, start, end, version):
        return self.industry_cache.copy(deep=True)

    def save_market_states(self, rows):
        self.saved_market.append(rows.copy(deep=True))
        self.market_cache = rows.copy(deep=True)
        return len(rows)

    def save_industry_states(self, rows):
        self.saved_industry.append(rows.copy(deep=True))
        self.industry_cache = rows.copy(deep=True)
        return len(rows)


def _bar(ts_code: str, trade_date: date, close: float) -> dict[str, object]:
    return {
        "ts_code": ts_code,
        "trade_date": trade_date,
        "continuous_close": close,
        "close": close,
        "amount_yuan": close * 1000,
        "volume_shares": close * 100,
        "turnover_rate_f": close / 10,
        "free_share": close * 10000,
        "is_tradable": True,
        "down_limit": close * 0.9,
    }


def _patch_compute(monkeypatch):
    def fake_market_state(bars, spec):
        dates = sorted(set(bars["trade_date"]))
        return pd.DataFrame(
            {
                "trade_date": dates,
                "member_count": [10] * len(dates),
                "quality_status": ["ok"] * len(dates),
                "market_index_ew": [1.0 + idx for idx in range(len(dates))],
            }
        )

    def fake_industry_state(bars, membership, market_state, spec):
        keys = membership[["index_code", "trade_date"]].drop_duplicates()
        keys = keys.sort_values(["index_code", "trade_date"], kind="mergesort")
        keys["member_count"] = [3] * len(keys)
        keys["quality_status"] = ["insufficient_members"] * len(keys)
        keys["industry_daily_return_equal_weight"] = [0.01] * len(keys)
        return keys.reset_index(drop=True)

    monkeypatch.setattr(
        "core.quant.context.builder.compute_market_state", fake_market_state
    )
    monkeypatch.setattr(
        "core.quant.context.builder.compute_industry_state", fake_industry_state
    )


def test_build_writes_metadata_and_returns_deterministic_signature(monkeypatch) -> None:
    _patch_compute(monkeypatch)
    repo = FakeRepository()

    result = ContextBuilder(repo).build(date(2026, 1, 5), date(2026, 1, 6))

    assert result.market_rows_written == 2
    assert result.industry_rows_written == 3
    assert len(result.data_signature) == 64
    assert repo.load_context_calls == [
        (date(2026, 1, 5), date(2026, 1, 6), ("600000.SH", "600001.SH"))
    ]
    market = repo.saved_market[-1]
    industry = repo.saved_industry[-1]
    assert set(market["universe_id"]) == {"mainboard"}
    assert set(market["feature_version"]) == {"market.v1"}
    assert set(market["data_signature"]) == {result.data_signature}
    assert set(industry["feature_version"]) == {"industry.sw_l1.v1"}
    assert set(industry["data_signature"]) == {result.data_signature}
    assert result.quality_warnings == ("industry: insufficient_members rows=3",)


def test_build_uses_prior_sessions_as_warmup_but_only_saves_requested_range(
    monkeypatch,
) -> None:
    _patch_compute(monkeypatch)
    repo = FakeRepository()
    requested_start = date(2026, 1, 5)
    prior_days = [requested_start - timedelta(days=3), requested_start - timedelta(days=1)]
    repo.bars = pd.concat(
        [
            pd.DataFrame([_bar("600000.SH", day, close=8.0 + idx)])
            for idx, day in enumerate(prior_days)
        ]
        + [repo.bars],
        ignore_index=True,
    )
    repo.membership = pd.concat(
        [
            pd.DataFrame(
                [
                    {
                        "ts_code": "600000.SH",
                        "trade_date": day,
                        "index_code": "801010.SI",
                    }
                ]
            )
            for day in prior_days
        ]
        + [repo.membership],
        ignore_index=True,
    )

    def load_trade_dates(start, end):
        return [day for day in prior_days if start <= day <= end]

    repo.load_trade_dates = load_trade_dates

    result = ContextBuilder(repo).build(requested_start, date(2026, 1, 6))

    assert result.market_rows_written == 2
    assert repo.load_context_calls[0][0] == prior_days[0]
    assert repo.saved_market[-1]["trade_date"].min() == requested_start
    assert repo.saved_industry[-1]["trade_date"].min() == requested_start


def test_build_uses_complete_cache_on_second_run_and_force_rewrites(monkeypatch) -> None:
    _patch_compute(monkeypatch)
    repo = FakeRepository()
    builder = ContextBuilder(repo)
    first = builder.build(date(2026, 1, 5), date(2026, 1, 6))

    second = builder.build(date(2026, 1, 5), date(2026, 1, 6))
    forced = builder.build(date(2026, 1, 5), date(2026, 1, 6), force=True)

    assert second.data_signature == first.data_signature
    assert second.market_rows_written == 0
    assert second.industry_rows_written == 0
    assert forced.data_signature == first.data_signature
    assert forced.market_rows_written == 2
    assert forced.industry_rows_written == 3
    assert len(repo.saved_market) == 2
    assert len(repo.saved_industry) == 2


def test_bar_content_change_with_same_data_version_rewrites_cache(monkeypatch) -> None:
    _patch_compute(monkeypatch)
    repo = FakeRepository()
    builder = ContextBuilder(repo)
    first = builder.build(date(2026, 1, 5), date(2026, 1, 6))
    repo.bars.loc[repo.bars["ts_code"].eq("600000.SH"), "close"] += 1.0
    repo.bars.loc[repo.bars["ts_code"].eq("600000.SH"), "turnover_rate_f"] += 0.5
    repo.bars.loc[repo.bars["ts_code"].eq("600000.SH"), "free_share"] += 100.0

    changed = builder.build(date(2026, 1, 5), date(2026, 1, 6))

    assert changed.data_signature != first.data_signature
    assert changed.market_rows_written == 2
    assert changed.industry_rows_written == 3


def test_membership_constituent_change_with_same_keys_rewrites_cache(
    monkeypatch,
) -> None:
    _patch_compute(monkeypatch)
    repo = FakeRepository()
    builder = ContextBuilder(repo)
    first = builder.build(date(2026, 1, 5), date(2026, 1, 6))
    repo.membership.loc[
        (repo.membership["trade_date"].eq(date(2026, 1, 5)))
        & (repo.membership["index_code"].eq("801010.SI")),
        "ts_code",
    ] = "600001.SH"

    changed = builder.build(date(2026, 1, 5), date(2026, 1, 6))

    assert changed.data_signature != first.data_signature
    assert changed.market_rows_written == 2
    assert changed.industry_rows_written == 3


def test_input_row_order_does_not_change_signature_or_cache_hit(monkeypatch) -> None:
    _patch_compute(monkeypatch)
    repo = FakeRepository()
    builder = ContextBuilder(repo)
    first = builder.build(date(2026, 1, 5), date(2026, 1, 6))
    repo.bars = repo.bars.iloc[::-1].reset_index(drop=True)
    repo.membership = repo.membership.iloc[::-1].reset_index(drop=True)

    reordered = builder.build(date(2026, 1, 5), date(2026, 1, 6))

    assert reordered.data_signature == first.data_signature
    assert reordered.market_rows_written == 0
    assert reordered.industry_rows_written == 0


def test_signature_changes_with_data_version_specs_and_universe(monkeypatch) -> None:
    _patch_compute(monkeypatch)
    repo = FakeRepository()
    base = ContextBuilder(repo).build(date(2026, 1, 5), date(2026, 1, 6), force=True)

    repo.version = "dv-2"
    changed_version = ContextBuilder(repo).build(
        date(2026, 1, 5), date(2026, 1, 6), force=True
    )
    changed_spec = ContextBuilder(
        repo,
        market_spec=replace(MarketContextSpec(), min_members=11),
    ).build(date(2026, 1, 5), date(2026, 1, 6), force=True)
    changed_universe = ContextBuilder(repo, universe_id="alt").build(
        date(2026, 1, 5), date(2026, 1, 6), force=True
    )

    assert len({
        base.data_signature,
        changed_version.data_signature,
        changed_spec.data_signature,
        changed_universe.data_signature,
    }) == 4


def test_cache_signature_mismatch_or_partial_coverage_rewrites(monkeypatch) -> None:
    _patch_compute(monkeypatch)
    repo = FakeRepository()
    builder = ContextBuilder(repo)
    first = builder.build(date(2026, 1, 5), date(2026, 1, 6))
    repo.market_cache.loc[repo.market_cache.index[0], "data_signature"] = "old"

    rewritten = builder.build(date(2026, 1, 5), date(2026, 1, 6))
    repo.industry_cache = repo.industry_cache.iloc[:1].copy()
    partial = builder.build(date(2026, 1, 5), date(2026, 1, 6))

    assert rewritten.market_rows_written == 2
    assert rewritten.industry_rows_written == 3
    assert partial.data_signature == first.data_signature
    assert partial.market_rows_written == 2
    assert partial.industry_rows_written == 3


def test_build_rejects_invalid_range_and_empty_inputs(monkeypatch) -> None:
    _patch_compute(monkeypatch)
    repo = FakeRepository()

    with pytest.raises(QuantError, match="start.*end"):
        ContextBuilder(repo).build(date(2026, 1, 7), date(2026, 1, 6))

    repo.bars = repo.bars.iloc[:0].copy()
    with pytest.raises(QuantError, match="no context bars"):
        ContextBuilder(repo).build(date(2026, 1, 5), date(2026, 1, 6))


def test_service_build_context_returns_jsonable_mapping(monkeypatch, tmp_path) -> None:
    _patch_compute(monkeypatch)
    repo = FakeRepository()
    service = QuantService(
        QuantSettings(db_path=tmp_path / "q.duckdb", runs_path=tmp_path / "runs"),
        repository=repo,
    )

    payload = service.build_context(date(2026, 1, 5), date(2026, 1, 6), force=True)

    assert payload["data_signature"]
    assert payload["market_rows_written"] == 2
    assert payload["industry_rows_written"] == 3
    assert payload["elapsed_seconds"] >= 0
    assert payload["quality_warnings"] == ["industry: insufficient_members rows=3"]
