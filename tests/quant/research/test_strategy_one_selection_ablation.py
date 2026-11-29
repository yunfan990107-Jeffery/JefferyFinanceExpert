from datetime import date
from types import SimpleNamespace

import duckdb
import pandas as pd

from core.quant.research.strategy_one_selection_ablation import (
    _industry_context,
    _variant_candidates,
)
from core.quant.research.strategy_one_industry_rank import rank_industry_breadth


def test_industry_context_returns_python_dates_for_discovery_window() -> None:
    connection = duckdb.connect()
    connection.execute(
        "CREATE TABLE raw_industry_member "
        "(ts_code VARCHAR, index_code VARCHAR, in_date DATE, out_date DATE)"
    )
    connection.execute(
        "CREATE TABLE industry_state_daily "
        "(trade_date DATE, index_code VARCHAR, feature_version VARCHAR, payload_json VARCHAR)"
    )
    connection.execute(
        "INSERT INTO raw_industry_member VALUES "
        "('000001.SZ', '801010.SI', DATE '2015-01-01', NULL)"
    )
    connection.execute(
        "INSERT INTO industry_state_daily VALUES "
        "(DATE '2020-12-31', '801010.SI', 'industry.sw_l1.v1', "
        "'{\"industry_excess_return_60d\": 0.02}')"
    )
    keys = pd.DataFrame({"ts_code": ["000001.SZ"], "trade_date": [date(2020, 12, 31)]})

    context = _industry_context(SimpleNamespace(connection=connection), keys)

    assert type(context.iloc[0].trade_date) is date
    assert context.trade_date.le(date(2020, 12, 31)).all()
    assert context.iloc[0].industry_excess_60d == 0.02


def test_selection_gates_change_only_intended_entry_signals() -> None:
    ranked = pd.DataFrame({
        "ts_code": ["A", "B", "C"],
        "trade_date": [date(2020, 1, 2)] * 3,
        "entry_hit": [True, True, True],
        "strong_only_day": [False, True, False],
        "rank_score": [0.9, 0.8, 0.7],
    })
    industry = pd.DataFrame({
        "ts_code": ["A", "B", "C"],
        "trade_date": [date(2020, 1, 2)] * 3,
        "industry_excess_60d": [0.01, 0.03, None],
    })

    baseline = _variant_candidates(ranked, "d23_baseline", industry, 0.02)
    breadth = _variant_candidates(ranked, "breadth_rebound_only", industry, 0.02)
    industry_gate = _variant_candidates(
        ranked, "exclude_hot_industry_60d", industry, 0.02
    )

    assert baseline.entry_hit.tolist() == [True, True, True]
    assert breadth.entry_hit.tolist() == [True, False, True]
    assert industry_gate.entry_hit.tolist() == [True, False, True]
    assert ranked.entry_hit.tolist() == [True, True, True]
    assert industry_gate.rank_score.tolist() == [0.9, 0.8, 0.7]


def test_industry_breadth_ranking_favors_early_reversal_without_dropping_hits() -> None:
    trade_date = date(2020, 1, 2)
    ranked = pd.DataFrame({
        "ts_code": ["A", "B", "C"],
        "trade_date": [trade_date] * 3,
        "entry_hit": [True, True, True],
        "strong_only_day": [False, False, False],
        "rank_score": [0.80, 0.82, 0.81],
    })
    industry = pd.DataFrame({
        "ts_code": ["A", "B", "C"],
        "trade_date": [trade_date] * 3,
        "industry_excess_60d": [0.01, 0.01, 0.01],
        "industry_above_ma20_ratio": [0.20, 0.90, None],
    })

    result = rank_industry_breadth(ranked, industry)

    assert result.entry_hit.tolist() == [True, True, True]
    assert result.rank_score.iloc[0] > result.rank_score.iloc[1]
    assert result.rank_score.iloc[2] == 0.8 * 0.81 + 0.2 * 0.5
