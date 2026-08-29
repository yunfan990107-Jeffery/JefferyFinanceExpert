from __future__ import annotations

import importlib
from dataclasses import FrozenInstanceError
from datetime import date

import pytest


def _contracts():
    return importlib.import_module("core.quant.contracts")


def test_standard_column_contract_is_unique_and_exact() -> None:
    contracts = _contracts()
    expected = (
        "ts_code",
        "trade_date",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "volume_shares",
        "amount_yuan",
        "adj_factor",
        "continuous_open",
        "continuous_high",
        "continuous_low",
        "continuous_close",
        "up_limit",
        "down_limit",
        "limit_status",
        "is_suspended",
        "is_st_approx",
        "is_tradable",
        "is_entry_eligible",
    )

    assert contracts.STANDARD_BAR_COLUMNS == expected
    assert len(expected) == len(set(expected))
    assert contracts.FACTOR_INDEX_COLUMNS == ("ts_code", "trade_date")


def test_enum_values_are_stable() -> None:
    contracts = _contracts()

    assert [item.value for item in contracts.OrderSide] == ["buy", "sell"]
    assert [item.value for item in contracts.OrderStatus] == [
        "pending",
        "filled",
        "rejected",
        "expired",
    ]
    assert [item.value for item in contracts.RejectReason] == [
        "suspended",
        "limit_locked",
        "t_plus_one",
        "insufficient_cash",
        "insufficient_position",
        "invalid_lot",
        "universe_ineligible",
        "data_quality",
        "volume_capacity",
    ]


def test_contract_dataclasses_are_frozen() -> None:
    contracts = _contracts()
    snapshot = contracts.DataSnapshot(
        data_version="v1",
        start_date=date(2026, 1, 5),
        end_date=date(2026, 1, 16),
        universe_hash="universe",
        quality_hash="quality",
    )

    with pytest.raises(FrozenInstanceError):
        snapshot.data_version = "v2"


def test_filled_decision_requires_only_a_fill() -> None:
    contracts = _contracts()
    fill = contracts.Fill(
        order_id="order-1",
        ts_code="600000.SH",
        side=contracts.OrderSide.BUY,
        trade_date=date(2026, 1, 6),
        quantity=100,
        price=10.0,
        commission=5.0,
        stamp_duty=0.0,
        transfer_fee=0.01,
        slippage=0.5,
    )

    decision = contracts.OrderDecision(status=contracts.OrderStatus.FILLED, fill=fill)
    assert decision.fill is fill
    assert decision.remaining_quantity == 0

    with pytest.raises(contracts.ContractError, match="FILLED"):
        contracts.OrderDecision(status=contracts.OrderStatus.FILLED)
    with pytest.raises(contracts.ContractError, match="FILLED"):
        contracts.OrderDecision(
            status=contracts.OrderStatus.FILLED,
            fill=fill,
            reject_reason=contracts.RejectReason.DATA_QUALITY,
        )


def test_rejected_decision_requires_only_a_reason() -> None:
    contracts = _contracts()
    decision = contracts.OrderDecision(
        status=contracts.OrderStatus.REJECTED,
        reject_reason=contracts.RejectReason.SUSPENDED,
    )
    assert decision.reject_reason is contracts.RejectReason.SUSPENDED

    with pytest.raises(contracts.ContractError, match="REJECTED"):
        contracts.OrderDecision(status=contracts.OrderStatus.REJECTED)


@pytest.mark.parametrize("status_name", ["PENDING", "EXPIRED"])
def test_non_terminal_decision_carries_no_fill_or_reason(status_name: str) -> None:
    contracts = _contracts()
    status = getattr(contracts.OrderStatus, status_name)

    assert contracts.OrderDecision(status=status).status is status
    with pytest.raises(contracts.ContractError, match=status_name):
        contracts.OrderDecision(
            status=status,
            reject_reason=contracts.RejectReason.DATA_QUALITY,
        )


def test_sample_bar_fixture_matches_contract_and_covers_market_states(
    sample_bar_rows: list[dict[str, object]],
) -> None:
    contracts = _contracts()

    assert len(sample_bar_rows) == 30
    assert all(tuple(row) == contracts.STANDARD_BAR_COLUMNS for row in sample_bar_rows)
    assert len({row["trade_date"] for row in sample_bar_rows}) == 10
    assert len({row["ts_code"] for row in sample_bar_rows}) == 3
    assert any(row["is_suspended"] for row in sample_bar_rows)
    assert any(row["limit_status"] == 3 for row in sample_bar_rows)
    assert any(row["limit_status"] == 6 for row in sample_bar_rows)
