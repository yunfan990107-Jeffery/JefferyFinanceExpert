from __future__ import annotations

import asyncio
import json
import math
import os
import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from core.research_snapshot import (
    ProjectDataProvider,
    SOURCE_PRIORITY,
    merge_sourced_fact,
)
from core.research_models import QualityGate
from tests.research_snapshot_samples import make_snapshot


def _assert_all_horizons_blocked(gate):
    assert gate.passed is False
    assert gate.blocked_horizons == ["short", "medium", "long"]


def test_snapshot_sample_uses_fixed_valid_research_dates():
    snapshot = make_snapshot()
    dates = [date.fromisoformat(row["date"]) for row in snapshot.kline]
    financial_dates = [
        date.fromisoformat(period["period"])
        for period in snapshot.fundamentals["periods"]
    ]

    assert snapshot.captured_at == datetime(2026, 8, 5, tzinfo=timezone.utc)
    assert len(dates) == len(set(dates)) == 120
    assert dates == sorted(dates)
    assert all(value.weekday() < 5 for value in dates)
    assert dates[-1] == date(2026, 8, 4)
    assert len(financial_dates) == len(set(financial_dates)) == 8


@pytest.mark.parametrize(
    ("code", "name"),
    [("60000", "示例股份"), ("6000000", "示例股份"), ("ABCDEF", "示例股份"), ("600000", "  ")],
)
def test_stock_identity_requires_six_digits_and_nonblank_name(code, name):
    gate = make_snapshot(code=code, name=name).evaluate_quality()

    assert "stock_identity" in gate.missing_items
    _assert_all_horizons_blocked(gate)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("date", "not-a-date"),
        ("open", True),
        ("high", float("nan")),
        ("low", 0),
        ("close", float("inf")),
        ("volume", True),
        ("volume", -1),
    ],
)
def test_invalid_kline_field_blocks_all_horizons(field, value):
    snapshot = make_snapshot()
    kline = [dict(row) for row in snapshot.kline]
    kline[10][field] = value

    if isinstance(value, float) and not math.isfinite(value):
        with pytest.raises(ValidationError):
            make_snapshot(kline=kline)
        return

    gate = make_snapshot(kline=kline).evaluate_quality()

    assert "kline_integrity" in gate.missing_items
    _assert_all_horizons_blocked(gate)


def test_invalid_ohlc_geometry_blocks_all_horizons():
    snapshot = make_snapshot()
    kline = [dict(row) for row in snapshot.kline]
    kline[10].update({"open": 102.0, "high": 101.0})

    gate = make_snapshot(kline=kline).evaluate_quality()

    assert "kline_integrity" in gate.missing_items
    _assert_all_horizons_blocked(gate)


@pytest.mark.parametrize("mode", ["duplicate", "descending"])
def test_kline_dates_must_be_unique_and_strictly_increasing(mode):
    snapshot = make_snapshot()
    kline = [dict(row) for row in snapshot.kline]
    if mode == "duplicate":
        kline[10]["date"] = kline[9]["date"]
    else:
        kline[9], kline[10] = kline[10], kline[9]

    gate = make_snapshot(kline=kline).evaluate_quality()

    assert "kline_integrity" in gate.missing_items
    _assert_all_horizons_blocked(gate)


@pytest.mark.parametrize("mismatch", ["date", "close"])
def test_latest_bar_must_match_latest_price(mismatch):
    snapshot = make_snapshot()
    price = dict(snapshot.price)
    if mismatch == "date":
        price["as_of"] = "2026-08-03"
    else:
        price["price"] = 101.0

    gate = make_snapshot(price=price).evaluate_quality()

    assert "latest_price_vs_kline" in gate.conflicts
    _assert_all_horizons_blocked(gate)


def test_latest_close_comparison_tolerates_small_float_noise():
    snapshot = make_snapshot()
    price = dict(snapshot.price)
    price["price"] = snapshot.kline[-1]["close"] + 5e-7

    gate = make_snapshot(price=price).evaluate_quality()

    assert "latest_price_vs_kline" not in gate.conflicts


def test_market_data_older_than_seven_days_is_stale():
    snapshot = make_snapshot()
    kline = [dict(row) for row in snapshot.kline]
    for row in kline:
        row["date"] = (date.fromisoformat(row["date"]) - timedelta(days=8)).isoformat()
    price = {"price": kline[-1]["close"], "as_of": kline[-1]["date"]}

    gate = make_snapshot(kline=kline, price=price).evaluate_quality()

    assert gate.stale_items == ["latest_price"]
    _assert_all_horizons_blocked(gate)


def test_financial_data_older_than_180_days_is_stale():
    snapshot = make_snapshot()
    fundamentals = dict(snapshot.fundamentals)
    fundamentals["as_of"] = "2026-02-05"

    gate = make_snapshot(fundamentals=fundamentals).evaluate_quality()

    assert "fundamentals_as_of" in gate.stale_items
    assert gate.score < 100
    _assert_all_horizons_blocked(gate)


def test_snapshot_rejects_non_json_fact_value():
    class MutableCustomValue:
        pass

    with pytest.raises(ValidationError):
        make_snapshot(valuation={"custom": MutableCustomValue()})


@pytest.mark.parametrize("future_block", ["market", "fundamentals"])
def test_future_data_dates_are_invalid(future_block):
    snapshot = make_snapshot()
    overrides = {}
    if future_block == "market":
        kline = [dict(row) for row in snapshot.kline]
        shift = date(2026, 8, 6) - date.fromisoformat(kline[-1]["date"])
        for row in kline:
            row["date"] = (date.fromisoformat(row["date"]) + shift).isoformat()
        overrides = {
            "kline": kline,
            "price": {"price": kline[-1]["close"], "as_of": kline[-1]["date"]},
        }
    else:
        fundamentals = dict(snapshot.fundamentals)
        fundamentals["as_of"] = "2026-08-06"
        overrides = {"fundamentals": fundamentals}

    gate = make_snapshot(**overrides).evaluate_quality()

    _assert_all_horizons_blocked(gate)


@pytest.mark.parametrize("mode", ["invalid", "duplicate"])
def test_financial_period_dates_must_be_valid_and_unique(mode):
    snapshot = make_snapshot()
    fundamentals = dict(snapshot.fundamentals)
    periods = [dict(period) for period in fundamentals["periods"]]
    periods[1]["period"] = "not-a-date" if mode == "invalid" else periods[0]["period"]
    fundamentals["periods"] = periods

    gate = make_snapshot(fundamentals=fundamentals).evaluate_quality()

    assert "fundamentals_periods" in gate.missing_items
    _assert_all_horizons_blocked(gate)


def test_empty_financial_periods_block_all_horizons():
    gate = make_snapshot(
        fundamentals={"as_of": "2026-06-30", "periods": []}
    ).evaluate_quality()

    assert "fundamentals_periods" in gate.missing_items
    _assert_all_horizons_blocked(gate)


@pytest.mark.parametrize(
    "missing_field",
    ["roe", "net_margin", "debt_ratio", "revenue", "net_profit"],
)
def test_financial_period_requires_every_metric(missing_field):
    snapshot = make_snapshot()
    fundamentals = dict(snapshot.fundamentals)
    periods = [dict(period) for period in fundamentals["periods"]]
    periods[0].pop(missing_field)
    fundamentals["periods"] = periods

    gate = make_snapshot(fundamentals=fundamentals).evaluate_quality()

    assert "fundamentals_periods" in gate.missing_items
    _assert_all_horizons_blocked(gate)


@pytest.mark.parametrize(
    "invalid_value",
    ["", None, float("nan"), float("inf"), float("-inf"), "not-a-number", True],
    ids=["empty", "none", "nan", "positive-inf", "negative-inf", "text", "bool"],
)
def test_financial_metric_must_be_parseable_finite_number(invalid_value):
    snapshot = make_snapshot()
    fundamentals = dict(snapshot.fundamentals)
    periods = [dict(period) for period in fundamentals["periods"]]
    periods[0]["roe"] = invalid_value
    fundamentals["periods"] = periods

    if isinstance(invalid_value, float) and not math.isfinite(invalid_value):
        with pytest.raises(ValidationError):
            make_snapshot(fundamentals=fundamentals)
        return

    gate = make_snapshot(fundamentals=fundamentals).evaluate_quality()

    assert "fundamentals_periods" in gate.missing_items
    _assert_all_horizons_blocked(gate)


def test_financial_debt_ratio_cannot_be_negative():
    snapshot = make_snapshot()
    fundamentals = dict(snapshot.fundamentals)
    periods = [dict(period) for period in fundamentals["periods"]]
    periods[0]["debt_ratio"] = -0.01
    fundamentals["periods"] = periods

    gate = make_snapshot(fundamentals=fundamentals).evaluate_quality()

    assert "fundamentals_periods" in gate.missing_items
    _assert_all_horizons_blocked(gate)


def test_missing_calculated_debt_ratio_blocks_all_horizons():
    snapshot = make_snapshot()
    fundamentals = dict(snapshot.fundamentals)
    periods = [dict(period) for period in fundamentals["periods"]]
    periods[0]["debt_ratio"] = None
    fundamentals["periods"] = periods

    gate = make_snapshot(fundamentals=fundamentals).evaluate_quality()

    assert "fundamentals_periods" in gate.missing_items
    _assert_all_horizons_blocked(gate)


def test_financial_numeric_strings_and_semantic_negative_values_are_valid():
    snapshot = make_snapshot()
    fundamentals = dict(snapshot.fundamentals)
    periods = [dict(period) for period in fundamentals["periods"]]
    periods[0].update(
        {
            "roe": "-1.5",
            "net_margin": "-0.25",
            "debt_ratio": "0",
            "revenue": "-10",
            "net_profit": "-2.5",
        }
    )
    fundamentals["periods"] = periods

    gate = make_snapshot(fundamentals=fundamentals).evaluate_quality()

    assert "fundamentals_periods" not in gate.missing_items


@pytest.mark.parametrize("mode", ["ascending", "duplicate"])
def test_financial_periods_must_be_strictly_latest_first(mode):
    snapshot = make_snapshot()
    fundamentals = dict(snapshot.fundamentals)
    periods = [dict(period) for period in fundamentals["periods"]]
    if mode == "ascending":
        periods.reverse()
        fundamentals["as_of"] = periods[0]["period"]
    else:
        periods[1]["period"] = periods[0]["period"]
    fundamentals["periods"] = periods

    gate = make_snapshot(fundamentals=fundamentals).evaluate_quality()

    assert "fundamentals_periods" in gate.missing_items
    _assert_all_horizons_blocked(gate)


def test_fundamentals_as_of_must_equal_latest_period():
    snapshot = make_snapshot()
    fundamentals = dict(snapshot.fundamentals)
    fundamentals["as_of"] = "2026-06-29"

    gate = make_snapshot(fundamentals=fundamentals).evaluate_quality()

    assert "fundamentals_periods" in gate.missing_items
    _assert_all_horizons_blocked(gate)


def test_three_complete_financial_years_satisfy_long_history():
    snapshot = make_snapshot()
    fundamentals = {
        "as_of": "2026-06-30",
        "periods": [
            {
                "period": period,
                "roe": 1.0,
                "net_margin": 1.0,
                "debt_ratio": 1.0,
                "revenue": 1.0,
                "net_profit": 1.0,
            }
            for period in (
                "2026-06-30",
                "2025-12-31",
                "2024-12-31",
                "2023-12-31",
            )
        ],
    }

    gate = make_snapshot(fundamentals=fundamentals).evaluate_quality()

    assert gate.passed is True
    assert gate.blocked_horizons == []


@pytest.mark.parametrize("missing_prefix", ["identity:", "kline:", "fundamentals:"])
def test_key_source_prefixes_are_required(missing_prefix):
    snapshot = make_snapshot()
    sources = [source for source in snapshot.sources if not source.name.startswith(missing_prefix)]

    gate = make_snapshot(sources=sources).evaluate_quality()

    assert f"source_{missing_prefix[:-1]}" in gate.missing_items
    _assert_all_horizons_blocked(gate)


def test_portfolio_source_is_required_only_for_nonempty_portfolio():
    snapshot = make_snapshot()
    sources = [source for source in snapshot.sources if not source.name.startswith("portfolio:")]

    populated_gate = make_snapshot(sources=sources).evaluate_quality()
    empty_gate = make_snapshot(portfolio={}, sources=sources).evaluate_quality()

    assert "source_portfolio" in populated_gate.missing_items
    assert "source_portfolio" not in empty_gate.missing_items


def test_snapshot_sample_sources_cover_all_nonempty_fact_blocks():
    snapshot = make_snapshot()
    expected_prefixes = {
        "identity:",
        "kline:",
        "fundamentals:",
        "valuation:",
        "industry_macro:",
        "portfolio:",
    }

    assert {source.name.split(":", 1)[0] + ":" for source in snapshot.sources} == expected_prefixes
    assert all(date.fromisoformat(source.as_of) <= snapshot.captured_at.date() for source in snapshot.sources)
    assert all(source.fetched_at == snapshot.captured_at for source in snapshot.sources)


@pytest.mark.parametrize(
    "invalid_name",
    [
        "identity:local_sqlite_stock_list",
        "identity:unsupported:local_sqlite_stock_list",
        "identity:structured_market_data:",
    ],
    ids=["missing-category", "unsupported-category", "missing-source-id"],
)
def test_quality_rejects_malformed_or_unsupported_persisted_source_category(invalid_name):
    snapshot = make_snapshot()
    sources = [
        source.model_copy(update={"name": invalid_name})
        if source.name.startswith("identity:")
        else source
        for source in snapshot.sources
    ]

    gate = make_snapshot(sources=sources).evaluate_quality()

    assert "source_identity" in gate.missing_items
    _assert_all_horizons_blocked(gate)


@pytest.mark.parametrize(
    ("block", "override"),
    [
        ("valuation", {"valuation": {"pe": 8.0}}),
        ("industry_macro", {"industry_macro": {"industry": "银行"}}),
        ("news_events", {"news_events": [{"title": "事件"}]}),
    ],
)
def test_every_nonempty_fact_block_requires_matching_source(block, override):
    snapshot = make_snapshot(**override)
    sources = [source for source in snapshot.sources if not source.name.startswith(f"{block}:")]

    gate = make_snapshot(**override, sources=sources).evaluate_quality()

    assert f"source_{block}" in gate.missing_items
    _assert_all_horizons_blocked(gate)


def test_empty_optional_fact_blocks_do_not_require_sources():
    snapshot = make_snapshot()
    optional_prefixes = ("valuation:", "industry_macro:", "news_events:")
    sources = [
        source
        for source in snapshot.sources
        if not source.name.startswith(optional_prefixes)
    ]

    gate = make_snapshot(
        valuation={},
        industry_macro={},
        news_events=[],
        sources=sources,
    ).evaluate_quality()

    assert not any(item in gate.missing_items for item in (
        "source_valuation",
        "source_industry_macro",
        "source_news_events",
    ))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("as_of", ""),
        ("as_of", "not-a-date"),
        ("fetched_at", datetime(2026, 8, 5)),
        ("fetched_at", datetime(2026, 8, 5, tzinfo=timezone.utc) + timedelta(seconds=2)),
    ],
    ids=["empty-as-of", "invalid-as-of", "naive-fetched-at", "future-fetched-at"],
)
def test_source_timestamp_must_be_valid_and_not_future(field, value):
    snapshot = make_snapshot()
    sources = list(snapshot.sources)
    index = next(
        position
        for position, source in enumerate(sources)
        if source.name.startswith("identity:")
    )
    sources[index] = sources[index].model_copy(update={field: value})

    gate = make_snapshot(sources=sources).evaluate_quality()

    assert "source_identity" in gate.missing_items
    _assert_all_horizons_blocked(gate)


@pytest.mark.parametrize(
    "fetched_at",
    [
        datetime(2020, 1, 1, tzinfo=timezone.utc),
        datetime(2026, 8, 5, tzinfo=timezone.utc) + timedelta(milliseconds=500),
    ],
    ids=["before-as-of", "after-captured-by-500ms"],
)
def test_source_fetch_time_must_stay_inside_fact_and_capture_times(fetched_at):
    snapshot = make_snapshot()
    sources = [
        source.model_copy(update={"fetched_at": fetched_at})
        if source.name.startswith("identity:")
        else source
        for source in snapshot.sources
    ]

    gate = make_snapshot(sources=sources).evaluate_quality()

    assert "source_identity" in gate.missing_items
    _assert_all_horizons_blocked(gate)


@pytest.mark.parametrize(
    "fetched_at",
    [
        datetime(2026, 8, 4, 12, tzinfo=timezone.utc),
        datetime(2026, 8, 5, tzinfo=timezone.utc),
    ],
    ids=["normal-order", "equal-to-captured"],
)
def test_source_fetch_time_accepts_normal_and_equal_ordering(fetched_at):
    snapshot = make_snapshot()
    sources = [
        source.model_copy(update={"fetched_at": fetched_at})
        if source.name.startswith("identity:")
        else source
        for source in snapshot.sources
    ]

    gate = make_snapshot(sources=sources).evaluate_quality()

    assert "source_identity" not in gate.missing_items


@pytest.mark.parametrize(
    ("prefix", "wrong_as_of", "expected_item"),
    [
        ("kline:", "2026-08-03", "source_kline"),
        ("fundamentals:", "2026-03-31", "source_fundamentals"),
    ],
)
def test_critical_source_as_of_must_match_fact_date(prefix, wrong_as_of, expected_item):
    snapshot = make_snapshot()
    sources = [
        source.model_copy(update={"as_of": wrong_as_of})
        if source.name.startswith(prefix)
        else source
        for source in snapshot.sources
    ]

    gate = make_snapshot(sources=sources).evaluate_quality()

    assert expected_item in gate.missing_items
    _assert_all_horizons_blocked(gate)


def test_identity_candidate_uses_database_mtime_and_actual_fetch_time(tmp_path):
    database = tmp_path / "market.sqlite"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE stock_list (code TEXT, name TEXT)")
    connection.execute("INSERT INTO stock_list VALUES ('600000', '浦发银行')")
    connection.commit()
    connection.close()
    fixed_mtime = datetime(2026, 8, 4, 12, tzinfo=timezone.utc).timestamp()
    os.utime(database, (fixed_mtime, fixed_mtime))

    before = datetime.now().astimezone()
    candidate = ProjectDataProvider(database).load_identity_candidates("600000")[0]
    after = datetime.now().astimezone()

    assert candidate.as_of == datetime.fromtimestamp(fixed_mtime).astimezone().date().isoformat()
    assert before <= candidate.fetched_at <= after
    assert candidate.fetched_at.utcoffset() is not None


def test_snapshot_nested_price_is_immutable():
    snapshot = make_snapshot()

    with pytest.raises((TypeError, AttributeError)):
        snapshot.price["price"] = 101.0


@pytest.mark.parametrize("operation", ["clear", "append"])
def test_snapshot_kline_collection_is_immutable(operation):
    snapshot = make_snapshot()

    with pytest.raises((TypeError, AttributeError)):
        if operation == "clear":
            snapshot.kline.clear()
        else:
            snapshot.kline.append(dict(snapshot.kline[-1]))


def test_snapshot_nested_financial_period_is_immutable():
    snapshot = make_snapshot()

    with pytest.raises((TypeError, AttributeError)):
        snapshot.fundamentals["periods"][0]["period"] = "2020-01-01"


def test_snapshot_serialization_round_trip_remains_deeply_frozen():
    from core.research_snapshot import ResearchSnapshot

    snapshot = make_snapshot()
    python_dump = snapshot.model_dump()
    json_dump = snapshot.model_dump_json()
    restored = ResearchSnapshot.model_validate_json(json_dump)

    assert python_dump["price"]["price"] == 100.0
    assert isinstance(python_dump["kline"], list)
    assert json.loads(json_dump)["fundamentals"]["periods"][0]["period"] == "2026-06-30"
    with pytest.raises((TypeError, AttributeError)):
        restored.price["price"] = 101.0
    with pytest.raises((TypeError, AttributeError)):
        restored.kline.append(dict(restored.kline[-1]))
    with pytest.raises((TypeError, AttributeError)):
        restored.fundamentals["periods"][0]["period"] = "2020-01-01"


def test_sourced_fact_value_is_json_serializable_and_deeply_frozen():
    from core.research_snapshot import SourcedFact

    fact = SourcedFact(
        value={"nested": [{"metric": 1.0}]},
        source_category="structured_market_data",
        source_name="kline:structured_market_data:test",
        as_of="2026-08-04",
        fetched_at=datetime(2026, 8, 5, tzinfo=timezone.utc),
    )

    assert json.loads(fact.model_dump_json())["value"] == {
        "nested": [{"metric": 1.0}]
    }
    with pytest.raises((TypeError, AttributeError)):
        fact.value["nested"][0]["metric"] = 2.0


@pytest.mark.parametrize("missing_field", ["source_category", "source_name", "fetched_at"])
def test_sourced_fact_requires_source_category_name_and_fetched_at(missing_field):
    from core.research_snapshot import SourcedFact

    values = {
        "value": 1.0,
        "source_category": "structured_market_data",
        "source_name": "kline:structured_market_data:test",
        "as_of": "2026-08-04",
        "fetched_at": datetime(2026, 8, 5, tzinfo=timezone.utc),
    }
    del values[missing_field]

    with pytest.raises(ValidationError):
        SourcedFact.model_validate(values)


@pytest.mark.parametrize(
    "source_name",
    ["kline:other_media:test", "kline:structured_market_data"],
    ids=["category-mismatch", "not-three-part"],
)
def test_sourced_fact_name_persists_matching_category(source_name):
    from core.research_snapshot import SourcedFact

    with pytest.raises(ValidationError):
        SourcedFact(
            value=1.0,
            source_category="structured_market_data",
            source_name=source_name,
            as_of="2026-08-04",
            fetched_at=datetime(2026, 8, 5, tzinfo=timezone.utc),
        )


@pytest.mark.parametrize(
    "invalid_value",
    [object(), {"set"}, float("nan"), float("inf"), float("-inf")],
    ids=["custom-object", "set", "nan", "positive-inf", "negative-inf"],
)
def test_sourced_fact_rejects_non_json_values(invalid_value):
    from core.research_snapshot import SourcedFact

    with pytest.raises(ValidationError):
        SourcedFact(
            value=invalid_value,
            source_category="structured_market_data",
            source_name="kline:structured_market_data:test",
            as_of="2026-08-04",
            fetched_at=datetime(2026, 8, 5, tzinfo=timezone.utc),
        )


def test_empty_kline_blocks_every_horizon():
    gate = make_snapshot(kline=[]).evaluate_quality()

    assert gate.passed is False
    assert gate.missing_items == ["kline_120"]
    assert gate.blocked_horizons == ["short", "medium", "long"]


def test_module_evaluate_quality_accepts_snapshot():
    from core.research_snapshot import evaluate_quality

    gate = evaluate_quality(make_snapshot(kline=[]))

    assert gate.missing_items == ["kline_120"]


def test_snapshot_method_delegates_to_module_function(monkeypatch):
    from core import research_snapshot

    expected = QualityGate(
        passed=True,
        score=100,
        missing_items=[],
        stale_items=[],
        conflicts=[],
        blocked_horizons=[],
    )
    monkeypatch.setattr(research_snapshot, "evaluate_quality", lambda snapshot: expected)

    assert make_snapshot().evaluate_quality() is expected


def test_one_financial_period_only_blocks_long_horizon():
    snapshot = make_snapshot()
    one_period = {
        "as_of": snapshot.fundamentals["as_of"],
        "periods": snapshot.fundamentals["periods"][:1],
    }

    gate = snapshot.model_copy(update={"fundamentals": one_period}).evaluate_quality()

    assert gate.passed is True
    assert gate.score == 90
    assert gate.missing_items == []
    assert gate.blocked_horizons == ["long"]


def test_snapshot_rejects_unknown_fields():
    with pytest.raises(ValidationError):
        make_snapshot(unknown="not allowed")


def test_missing_and_conflicting_data_score_and_block_every_horizon():
    snapshot = make_snapshot(
        code="",
        price={"price": None},
        kline=[],
        fundamentals={"periods": []},
        data_conflicts=["price: source-a vs source-b"],
    )

    gate = snapshot.evaluate_quality()

    assert gate.passed is False
    assert gate.score == 0
    assert gate.missing_items == [
        "stock_identity",
        "latest_price",
        "kline_120",
        "fundamentals_as_of",
        "fundamentals_periods",
        "source_fundamentals",
    ]
    assert gate.conflicts == ["price: source-a vs source-b"]
    assert gate.blocked_horizons == ["short", "medium", "long"]


def test_whitespace_identity_and_as_of_values_are_missing():
    gate = make_snapshot(
        code=" ",
        name="\t",
        price={"price": 100.0, "as_of": "  "},
        fundamentals={"as_of": "\n", "periods": [{}] * 8},
    ).evaluate_quality()

    assert gate.missing_items == [
        "stock_identity",
        "latest_price",
        "fundamentals_as_of",
        "fundamentals_periods",
        "source_kline",
        "source_fundamentals",
    ]


@pytest.mark.parametrize(
    "invalid_price",
    ["", "100", float("nan"), float("inf"), float("-inf"), 0, -1, True],
    ids=["empty", "numeric-string", "nan", "positive-inf", "negative-inf", "zero", "negative", "bool"],
)
def test_latest_price_requires_positive_finite_number(invalid_price):
    if isinstance(invalid_price, float) and not math.isfinite(invalid_price):
        with pytest.raises(ValidationError):
            make_snapshot(price={"price": invalid_price, "as_of": "2026-08-04"})
        return
    gate = make_snapshot(
        price={"price": invalid_price, "as_of": "2026-08-04"}
    ).evaluate_quality()

    assert "latest_price" in gate.missing_items


@pytest.mark.parametrize(
    "invalid_as_of",
    ["", "  ", None, 20260804, "not-a-date", "2026-02-30"],
    ids=["empty", "whitespace", "none", "non-string", "invalid", "invalid-calendar-date"],
)
def test_latest_price_requires_iso_date_string(invalid_as_of):
    gate = make_snapshot(
        price={"price": 100.0, "as_of": invalid_as_of}
    ).evaluate_quality()

    assert "latest_price" in gate.missing_items


@pytest.mark.parametrize("valid_price", [100, 100.5])
def test_latest_price_accepts_positive_finite_int_or_float(valid_price):
    gate = make_snapshot(
        price={"price": valid_price, "as_of": "2026-08-04"}
    ).evaluate_quality()

    assert "latest_price" not in gate.missing_items


def test_source_priority_matches_research_policy():
    assert SOURCE_PRIORITY == {
        "exchange_disclosure": 100,
        "company_report": 95,
        "regulator": 95,
        "structured_market_data": 90,
        "mainstream_financial_media": 60,
        "other_media": 30,
    }


def test_higher_priority_sourced_fact_wins():
    conflicts = []
    current = {
        "value": 99.0,
        "source_category": "other_media",
        "source_name": "source-a",
    }
    incoming = {
        "value": 100.0,
        "source_category": "structured_market_data",
        "source_name": "source-b",
    }

    merged = merge_sourced_fact("price", current, incoming, conflicts)

    assert merged == incoming
    assert merged["source_category"] == "structured_market_data"
    assert conflicts == []


def test_equal_priority_disagreement_records_both_sources():
    conflicts = []
    current = {
        "value": 99.0,
        "source_category": "company_report",
        "source_name": "source-a",
    }
    incoming = {
        "value": 100.0,
        "source_category": "regulator",
        "source_name": "source-b",
    }

    merged = merge_sourced_fact("revenue", current, incoming, conflicts)

    assert merged == current
    assert conflicts == ["revenue: source-a vs source-b"]


def test_project_provider_loads_prefixed_identity(tmp_path):
    database = tmp_path / "market.sqlite"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE stock_list (code TEXT, name TEXT)")
    connection.execute("INSERT INTO stock_list VALUES (?, ?)", ("600000", "浦发银行"))
    connection.commit()
    connection.close()

    provider = ProjectDataProvider(database)

    assert provider.load_identity("sh.600000") == {"code": "600000", "name": "浦发银行"}


@pytest.mark.parametrize(
    ("stored_code", "query_code", "expected_code", "name"),
    [
        ("sh600000", "sh.600000", "600000", "浦发银行"),
        ("sz000001", "sz.000001", "000001", "平安银行"),
        ("bj430047", "bj.430047", "430047", "诺思兰德"),
    ],
)
def test_project_provider_normalises_database_code_prefixes(
    tmp_path,
    stored_code,
    query_code,
    expected_code,
    name,
):
    database = tmp_path / "market.sqlite"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE stock_list (code TEXT, name TEXT)")
    connection.execute("INSERT INTO stock_list VALUES (?, ?)", (stored_code, name))
    connection.commit()
    connection.close()

    provider = ProjectDataProvider(database)

    assert provider.load_identity(query_code) == {"code": expected_code, "name": name}


@pytest.mark.parametrize(
    ("stored_code", "query_code", "expected_code"),
    [
        ("SH.600000", "sh600000", "600000"),
        ("sz.000001", "SZ000001", "000001"),
        ("BJ430047", "bj.430047", "430047"),
    ],
)
def test_project_provider_supports_case_and_optional_dot_in_database_prefix(
    tmp_path,
    stored_code,
    query_code,
    expected_code,
):
    database = tmp_path / "market.sqlite"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE stock_list (code TEXT, name TEXT)")
    connection.execute("INSERT INTO stock_list VALUES (?, ?)", (stored_code, "真实名称"))
    connection.commit()
    connection.close()

    result = ProjectDataProvider(database).load_identity(query_code)

    assert result == {"code": expected_code, "name": "真实名称"}


def test_project_provider_missing_database_is_not_created(tmp_path):
    database = tmp_path / "missing.sqlite"

    result = ProjectDataProvider(database).load_identity("600000")

    assert result == {"code": "600000", "name": ""}
    assert database.exists() is False


def test_project_provider_uses_read_only_uri_and_closes_connection(monkeypatch, tmp_path):
    database = tmp_path / "market.sqlite"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE stock_list (code TEXT, name TEXT)")
    connection.execute("INSERT INTO stock_list VALUES ('600000', '浦发银行')")
    connection.commit()
    connection.close()
    original_connect = sqlite3.connect
    calls = []
    opened_connections = []

    def recording_connect(*args, **kwargs):
        calls.append((args, kwargs))
        opened = original_connect(*args, **kwargs)
        opened_connections.append(opened)
        return opened

    monkeypatch.setattr(sqlite3, "connect", recording_connect)

    result = ProjectDataProvider(database).load_identity("600000")

    assert result == {"code": "600000", "name": "浦发银行"}
    assert calls[0][1]["uri"] is True
    assert str(calls[0][0][0]).endswith("?mode=ro")
    with pytest.raises(sqlite3.ProgrammingError):
        opened_connections[0].execute("SELECT 1")


def test_project_provider_delegates_market_and_portfolio_loads(monkeypatch, tmp_path):
    from core import data_fetcher, portfolio

    monkeypatch.setattr(
        data_fetcher,
        "get_kline",
        lambda code, days: [{"date": "2026-08-04", "close": 100.0, "days": days}],
    )
    monkeypatch.setattr(
        data_fetcher,
        "get_financial_history",
        lambda code, periods: {"as_of": "2026-06-30", "periods": [periods]},
    )
    monkeypatch.setattr(
        portfolio,
        "get_portfolio",
        lambda: {"positions": [{"code": "600000", "cost": 105.0}]},
    )
    provider = ProjectDataProvider(tmp_path / "unused.sqlite")

    assert provider.load_kline("sh600000")[0]["days"] == 500
    assert provider.load_fundamentals("sh600000")["periods"] == [12]
    assert provider.load_portfolio("sh600000") == {"code": "600000", "cost": 105.0}


def test_build_snapshot_assembles_four_fact_blocks_with_source_stamps(tmp_path, monkeypatch):
    database = tmp_path / "market.sqlite"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE stock_list (code TEXT, name TEXT)")
    connection.execute("INSERT INTO stock_list VALUES ('600000', '浦发银行')")
    connection.commit()
    connection.close()
    fixed_mtime = datetime(2026, 8, 4, 12, tzinfo=timezone.utc).timestamp()
    os.utime(database, (fixed_mtime, fixed_mtime))
    provider = ProjectDataProvider(database)
    fetched_at = datetime(2026, 8, 5, tzinfo=timezone.utc)
    monkeypatch.setattr(
        "core.research_snapshot.data_fetcher.get_kline_with_source",
        lambda code, days: {
            "data": [
                {"date": "2026-08-01", "close": 98.0},
                {"date": "2026-08-04", "close": 100.0},
            ],
            "source_id": "daily_k",
            "source_category": "structured_market_data",
            "as_of": "2026-08-04",
            "fetched_at": fetched_at,
        },
    )
    provider.load_fundamentals = lambda code: {
        "as_of": "2026-06-30",
        "periods": [{"period": "2026-06-30"}],
    }
    provider.load_portfolio = lambda code: {"code": "600000", "cost": 105.0}

    snapshot = asyncio.run(provider.build_snapshot("sh.600000"))

    assert snapshot.code == "600000"
    assert snapshot.name == "浦发银行"
    assert snapshot.price == {"price": 100.0, "as_of": "2026-08-04"}
    assert snapshot.fundamentals["as_of"] == "2026-06-30"
    assert snapshot.portfolio["cost"] == 105.0
    assert snapshot.valuation == {}
    assert snapshot.industry_macro == {}
    assert snapshot.news_events == ()
    assert snapshot.captured_at.utcoffset() is not None
    assert len(snapshot.sources) == 4
    sources = {source.name: source for source in snapshot.sources}
    identity_source = sources["identity:structured_market_data:local_sqlite_stock_list"]
    assert identity_source.as_of == datetime.fromtimestamp(fixed_mtime).astimezone().date().isoformat()
    assert identity_source.fetched_at <= snapshot.captured_at
    assert identity_source.fetched_at.utcoffset() is not None
    assert sources["kline:structured_market_data:daily_k"].as_of == "2026-08-04"
    assert sources[
        "fundamentals:structured_market_data:"
        "akshare_em_financial_analysis_and_balance_sheet"
    ].as_of == "2026-06-30"
    assert sources["portfolio:structured_market_data:local_state"].as_of == snapshot.captured_at.date().isoformat()


def test_build_snapshot_propagates_equal_priority_candidate_conflict(tmp_path):
    from core.research_snapshot import SourcedFact

    provider = ProjectDataProvider(tmp_path / "unused.sqlite")
    base = make_snapshot()
    kline_a = [dict(row) for row in base.kline]
    kline_b = [dict(row) for row in base.kline]
    kline_b[-1]["close"] = 100.5
    provider.load_identity_candidates = lambda code: [
        SourcedFact(
            value={"code": "600000", "name": "浦发银行"},
            source_category="structured_market_data",
            source_name="identity:structured_market_data:source-a",
            as_of="",
            fetched_at=base.captured_at,
        )
    ]
    provider.load_kline_candidates = lambda code: [
        SourcedFact(
            value=kline_a,
            source_category="structured_market_data",
            source_name="kline:structured_market_data:source-a",
            as_of="2026-08-04",
            fetched_at=base.captured_at,
        ),
        SourcedFact(
            value=kline_b,
            source_category="structured_market_data",
            source_name="kline:structured_market_data:source-b",
            as_of="2026-08-04",
            fetched_at=base.captured_at,
        ),
    ]
    provider.load_fundamentals_candidates = lambda code: [
        SourcedFact(
            value=base.fundamentals,
            source_category="structured_market_data",
            source_name="fundamentals:structured_market_data:source-a",
            as_of="2026-06-30",
            fetched_at=base.captured_at,
        )
    ]
    provider.load_portfolio_candidates = lambda code: [
        SourcedFact(
            value={},
            source_category="structured_market_data",
            source_name="portfolio:structured_market_data:source-a",
            as_of="",
            fetched_at=base.captured_at,
        )
    ]

    snapshot = asyncio.run(provider.build_snapshot("600000"))
    gate = snapshot.evaluate_quality()

    assert snapshot.data_conflicts == (
        "kline: kline:structured_market_data:source-a vs "
        "kline:structured_market_data:source-b",
    )
    assert gate.conflicts == list(snapshot.data_conflicts)
    _assert_all_horizons_blocked(gate)
