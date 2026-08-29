from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.engine.portfolio import Portfolio, Position


def _action_frame(**overrides) -> pd.DataFrame:
    row = {
        "ts_code": "600000.SH",
        "end_date": date(2023, 12, 31),
        "ann_date": date(2024, 6, 5),
        "div_proc": "实施",
        "stk_div": 0.2,
        "stk_bo_rate": 0.0,
        "stk_co_rate": 0.0,
        "cash_div": 0.2,
        "cash_div_tax": 0.18,
        "record_date": date(2024, 6, 7),
        "ex_date": date(2024, 6, 10),
        "pay_date": date(2024, 6, 12),
        "div_listdate": date(2024, 6, 13),
        "imp_ann_date": date(2024, 6, 5),
        "base_date": date(2023, 12, 31),
        "base_share": 1_000_000.0,
    }
    row.update(overrides)
    return pd.DataFrame([row])


def _held_portfolio() -> Portfolio:
    portfolio = Portfolio(100_000)
    portfolio.positions["600000.SH"] = Position(
        shares=1000, cost_amount=10_000
    )
    return portfolio


def test_cash_dividend_is_receivable_on_ex_date_and_cash_on_pay_date() -> None:
    portfolio = _held_portfolio()
    book = CorporateActionBook(_action_frame(stk_div=0.0))
    book.capture_record_date(date(2024, 6, 7), portfolio)

    book.on_day_start(date(2024, 6, 10), portfolio)

    assert portfolio.cash == pytest.approx(100_000)
    assert portfolio.cash_receivable == pytest.approx(200)
    assert portfolio.equity({"600000.SH": 9.8}) == pytest.approx(110_000)

    book.on_day_start(date(2024, 6, 12), portfolio)
    assert portfolio.cash == pytest.approx(100_200)
    assert portfolio.cash_receivable == pytest.approx(0)


def test_stock_dividend_is_valued_on_ex_date_and_sellable_on_list_date() -> None:
    portfolio = _held_portfolio()
    book = CorporateActionBook(_action_frame(cash_div=0.0, cash_div_tax=0.0))
    book.capture_record_date(date(2024, 6, 7), portfolio)

    book.on_day_start(date(2024, 6, 10), portfolio)

    position = portfolio.positions["600000.SH"]
    assert position.shares == 1000
    assert position.pending_shares == 200
    assert portfolio.market_value({"600000.SH": 10.0}) == pytest.approx(12_000)

    book.on_day_start(date(2024, 6, 13), portfolio)
    assert position.shares == 1200
    assert position.pending_shares == 0
    assert position.average_cost == pytest.approx(10_000 / 1200)


def test_missing_cash_div_uses_tax_field_and_marks_approximation() -> None:
    book = CorporateActionBook(_action_frame(cash_div=None, cash_div_tax=0.18))

    assert book.uses_cash_tax_approximation
