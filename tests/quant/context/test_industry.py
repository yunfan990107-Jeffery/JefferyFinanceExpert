import pandas as pd
import pytest

from core.quant.context.industry import IndustryContextSpec, compute_industry_state
from core.quant.errors import QuantError


def _bar(
    ts_code: str,
    day: int,
    close: float,
    *,
    amount_yuan: float = 100.0,
    turnover_rate_f: float = 1.0,
    free_share: float = 100.0,
    is_tradable: bool = True,
) -> dict:
    return {
        "ts_code": ts_code,
        "trade_date": pd.Timestamp("2024-01-01") + pd.Timedelta(days=day - 1),
        "continuous_close": close,
        "amount_yuan": amount_yuan,
        "turnover_rate_f": turnover_rate_f,
        "free_share": free_share,
        "is_tradable": is_tradable,
    }


def _membership(ts_code: str, day: int, index_code: str) -> dict:
    return {
        "ts_code": ts_code,
        "trade_date": pd.Timestamp("2024-01-01") + pd.Timedelta(days=day - 1),
        "index_code": index_code,
    }


def _market(days: int, *, returns: list[float] | None = None) -> pd.DataFrame:
    if returns is None:
        returns = [0.0] * days
    index = []
    level = 1.0
    for value in returns:
        level *= 1 + value
        index.append(level)
    return pd.DataFrame(
        {
            "trade_date": [pd.Timestamp("2024-01-01") + pd.Timedelta(days=i) for i in range(days)],
            "market_index_ew": index,
        }
    )


def test_compute_industry_state_validates_required_columns():
    bars = pd.DataFrame([_bar("A", 1, 10.0)]).drop(columns=["amount_yuan"])
    membership = pd.DataFrame([_membership("A", 1, "801010.SI")])
    market_state = _market(1)

    with pytest.raises(QuantError, match="amount_yuan"):
        compute_industry_state(bars, membership, market_state)


def test_compute_industry_state_does_not_mutate_inputs():
    bars = pd.DataFrame([_bar("A", 1, 10.0), _bar("A", 2, 11.0)])
    membership = pd.DataFrame([_membership("A", 1, "801010.SI"), _membership("A", 2, "801010.SI")])
    market_state = _market(2)
    original_bars = bars.copy(deep=True)
    original_membership = membership.copy(deep=True)
    original_market_state = market_state.copy(deep=True)

    compute_industry_state(bars, membership, market_state, IndustryContextSpec(min_members=1))

    pd.testing.assert_frame_equal(bars, original_bars)
    pd.testing.assert_frame_equal(membership, original_membership)
    pd.testing.assert_frame_equal(market_state, original_market_state)


def test_industry_equal_and_float_weighted_returns_are_hand_calculated():
    bars = pd.DataFrame(
        [
            _bar("LEADER", 1, 10.0, free_share=1000.0),
            _bar("SMALL1", 1, 10.0, free_share=10.0),
            _bar("SMALL2", 1, 10.0, free_share=10.0),
            _bar("LEADER", 2, 11.0, free_share=1000.0),
            _bar("SMALL1", 2, 9.0, free_share=10.0),
            _bar("SMALL2", 2, 9.0, free_share=10.0),
        ]
    )
    membership = pd.DataFrame(
        [_membership(code, day, "801010.SI") for code in ("LEADER", "SMALL1", "SMALL2") for day in (1, 2)]
    )

    result = compute_industry_state(bars, membership, _market(2), IndustryContextSpec(min_members=3))
    day2 = result[result["trade_date"] == pd.Timestamp("2024-01-02")].iloc[0]

    assert day2["quality_status"] == "ok"
    assert day2["member_count"] == 3
    assert day2["industry_daily_return_equal_weight"] == pytest.approx((-0.1) / 3)
    assert day2["industry_daily_return_float_weight"] > 0
    assert day2["industry_advancer_ratio"] == pytest.approx(1 / 3)
    assert day2["equal_weight_minus_float_weight_return"] < 0


def test_point_in_time_membership_and_missing_nontradable_members_are_not_counted_as_declines():
    bars = pd.DataFrame(
        [
            _bar("A", 1, 10.0),
            _bar("B", 1, 10.0, is_tradable=False),
            _bar("A", 2, 11.0),
            _bar("B", 2, 10.0, is_tradable=False),
        ]
    )
    membership = pd.DataFrame(
        [
            _membership("A", 1, "OLD"),
            _membership("B", 1, "OLD"),
            _membership("A", 2, "NEW"),
            _membership("B", 2, "NEW"),
        ]
    )

    result = compute_industry_state(bars, membership, _market(2), IndustryContextSpec(min_members=1))

    assert result[["index_code", "trade_date"]].apply(tuple, axis=1).tolist() == [
        ("NEW", pd.Timestamp("2024-01-02")),
        ("OLD", pd.Timestamp("2024-01-01")),
    ]
    day2 = result[result["index_code"] == "NEW"].iloc[0]
    assert day2["member_count"] == 1
    assert day2["industry_advancer_ratio"] == pytest.approx(1.0)


def test_insufficient_members_keeps_metadata_and_sets_feature_columns_na():
    bars = pd.DataFrame([_bar("A", 1, 10.0), _bar("A", 2, 11.0)])
    membership = pd.DataFrame([_membership("A", 1, "801010.SI"), _membership("A", 2, "801010.SI")])

    result = compute_industry_state(bars, membership, _market(2), IndustryContextSpec(min_members=2))
    day2 = result[result["trade_date"] == pd.Timestamp("2024-01-02")].iloc[0]

    assert day2["index_code"] == "801010.SI"
    assert day2["member_count"] == 1
    assert day2["quality_status"] == "insufficient_members"
    assert pd.isna(day2["industry_daily_return_equal_weight"])
    assert pd.isna(day2["industry_amount_share"])


def test_relative_return_amount_share_and_persistence_features_are_transparent():
    rows = []
    for day in range(1, 12):
        rows.extend(
            [
                _bar("A", day, 10.0 + day, amount_yuan=80.0, free_share=100.0),
                _bar("B", day, 10.0 + day, amount_yuan=20.0, free_share=100.0),
                _bar("C", day, 10.0 + day, amount_yuan=100.0, free_share=100.0),
                _bar("D", day, 20.0 + day, amount_yuan=100.0, free_share=100.0),
                _bar("E", day, 20.0 + day, amount_yuan=100.0, free_share=100.0),
                _bar("F", day, 20.0 + day, amount_yuan=100.0, free_share=100.0),
            ]
        )
    membership = pd.DataFrame(
        [
            _membership(code, day, "STRONG" if code in {"A", "B", "C"} else "WEAK")
            for code in "ABCDEF"
            for day in range(1, 12)
        ]
    )

    result = compute_industry_state(
        pd.DataFrame(rows),
        membership,
        _market(11),
        IndustryContextSpec(min_members=3),
    )
    strong = result[(result["index_code"] == "STRONG") & (result["trade_date"] == pd.Timestamp("2024-01-11"))].iloc[0]

    assert strong["industry_amount_share"] == pytest.approx(0.4)
    assert strong["industry_excess_return_5d"] > 0
    assert strong["positive_excess_days_10d"] >= 1
    assert strong["top_quintile_rank_days_10d"] >= 1
    assert 0 <= strong["industry_rank_stability_10d"] <= 1
    assert strong["crowding_risk_label"] in {"normal", "elevated_crowding_risk"}


def test_market_return_columns_can_supply_baseline_without_market_index():
    rows = []
    for day in range(1, 8):
        rows.extend(
            [
                _bar("A", day, 10.0 + day, free_share=100.0),
                _bar("B", day, 10.0 + day, free_share=100.0),
                _bar("C", day, 10.0 + day, free_share=100.0),
                _bar("D", day, 20.0 + day * 0.1, free_share=100.0),
                _bar("E", day, 20.0 + day * 0.1, free_share=100.0),
                _bar("F", day, 20.0 + day * 0.1, free_share=100.0),
            ]
        )
    membership = pd.DataFrame(
        [
            _membership(code, day, "FAST" if code in {"A", "B", "C"} else "SLOW")
            for code in "ABCDEF"
            for day in range(1, 8)
        ]
    )
    market_state = pd.DataFrame(
        {
            "trade_date": [pd.Timestamp("2024-01-01") + pd.Timedelta(days=i) for i in range(7)],
            "market_return_5d_ew": [pd.NA, pd.NA, pd.NA, pd.NA, pd.NA, 0.10, 0.10],
            "market_return_10d_ew": [pd.NA] * 7,
            "market_return_20d_ew": [pd.NA] * 7,
            "market_return_60d_ew": [pd.NA] * 7,
        }
    )

    result = compute_industry_state(pd.DataFrame(rows), membership, market_state, IndustryContextSpec(min_members=3))
    last = result[
        (result["index_code"] == "FAST")
        & (result["trade_date"] == pd.Timestamp("2024-01-07"))
    ].iloc[0]

    assert last["industry_excess_return_5d"] == pytest.approx(last["industry_return_equal_weight_5d"] - 0.10)
    assert pd.isna(last["positive_excess_days_10d"])
    assert last["top_quintile_rank_days_10d"] == 2
    assert last["industry_rank_stability_10d"] == pytest.approx(1.0)


def test_daily_persistence_features_preserve_valid_counts_when_inputs_are_available():
    rows = []
    for day in range(1, 8):
        rows.extend(
            [
                _bar("A", day, 10.0 + day, free_share=100.0),
                _bar("B", day, 10.0 + day, free_share=100.0),
                _bar("C", day, 10.0 + day, free_share=100.0),
                _bar("D", day, 20.0 + day * 0.1, free_share=100.0),
                _bar("E", day, 20.0 + day * 0.1, free_share=100.0),
                _bar("F", day, 20.0 + day * 0.1, free_share=100.0),
            ]
        )
    membership = pd.DataFrame(
        [
            _membership(code, day, "FAST" if code in {"A", "B", "C"} else "SLOW")
            for code in "ABCDEF"
            for day in range(1, 8)
        ]
    )

    result = compute_industry_state(
        pd.DataFrame(rows),
        membership,
        _market(7),
        IndustryContextSpec(min_members=3),
    )
    fast = result[
        (result["index_code"] == "FAST")
        & (result["trade_date"] == pd.Timestamp("2024-01-07"))
    ].iloc[0]

    assert fast["positive_excess_days_10d"] == 6
    assert fast["top_quintile_rank_days_10d"] == 2
    assert 0 <= fast["industry_rank_stability_10d"] <= 1


def test_future_changes_do_not_modify_past_industry_output():
    rows = [_bar(code, day, 10.0 + day, free_share=100.0) for code in ("A", "B", "C") for day in range(1, 8)]
    membership = pd.DataFrame([_membership(code, day, "801010.SI") for code in ("A", "B", "C") for day in range(1, 8)])
    base = pd.DataFrame(rows)
    changed = base.copy(deep=True)
    changed.loc[changed["trade_date"] > pd.Timestamp("2024-01-05"), "continuous_close"] *= 100

    spec = IndustryContextSpec(min_members=3)
    base_day = compute_industry_state(base, membership, _market(7), spec)
    changed_day = compute_industry_state(changed, membership, _market(7), spec)

    expected = base_day[base_day["trade_date"] == pd.Timestamp("2024-01-05")].reset_index(drop=True)
    actual = changed_day[changed_day["trade_date"] == pd.Timestamp("2024-01-05")].reset_index(drop=True)
    pd.testing.assert_frame_equal(actual, expected)
