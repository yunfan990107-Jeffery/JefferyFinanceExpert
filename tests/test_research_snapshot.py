from __future__ import annotations

import asyncio
import sqlite3

import pytest
from pydantic import ValidationError

from core.research_snapshot import (
    ProjectDataProvider,
    SOURCE_PRIORITY,
    merge_sourced_fact,
)
from core.research_models import QualityGate
from tests.research_snapshot_samples import make_snapshot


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
    ]


@pytest.mark.parametrize(
    "invalid_price",
    ["", "100", float("nan"), float("inf"), float("-inf"), 0, -1, True],
    ids=["empty", "numeric-string", "nan", "positive-inf", "negative-inf", "zero", "negative", "bool"],
)
def test_latest_price_requires_positive_finite_number(invalid_price):
    gate = make_snapshot(
        price={"price": invalid_price, "as_of": "2026-08-04"}
    ).evaluate_quality()

    assert gate.missing_items == ["latest_price"]


@pytest.mark.parametrize(
    "invalid_as_of",
    ["", "  ", None, 20260804, "not-a-date", "2026-02-30"],
    ids=["empty", "whitespace", "none", "non-string", "invalid", "invalid-calendar-date"],
)
def test_latest_price_requires_iso_date_string(invalid_as_of):
    gate = make_snapshot(
        price={"price": 100.0, "as_of": invalid_as_of}
    ).evaluate_quality()

    assert gate.missing_items == ["latest_price"]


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


def test_build_snapshot_assembles_four_fact_blocks_with_source_stamps(tmp_path):
    provider = ProjectDataProvider(tmp_path / "unused.sqlite")
    provider.load_identity = lambda code: {"code": "600000", "name": "浦发银行"}
    provider.load_kline = lambda code: [
        {"date": "2026-08-01", "close": 98.0},
        {"date": "2026-08-04", "close": 100.0},
    ]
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
    assert snapshot.news_events == []
    assert snapshot.captured_at.utcoffset() is not None
    assert len(snapshot.sources) == 4
    sources = {source.name: source for source in snapshot.sources}
    assert sources["structured_market_data:kline"].as_of == "2026-08-04"
    assert sources["company_report:fundamentals"].as_of == "2026-06-30"
    assert sources["local_database:stock_list"].as_of == snapshot.captured_at.date().isoformat()
    assert sources["local_database:portfolio"].as_of == snapshot.captured_at.date().isoformat()
