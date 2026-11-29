from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
import duckdb

from core.quant.research.factor_census_panel import (
    attach_neutral_targets,
    build_year_panel,
    compute_feature_batch,
    compute_universal_features,
    merge_research_features,
    slot_returns,
)


def _bars(periods: int = 80) -> pd.DataFrame:
    dates = pd.bdate_range("2025-09-01", periods=periods)
    close = pd.Series(np.linspace(10.0, 14.0, periods))
    pre_close = close.shift(1).fillna(close.iloc[0])
    return pd.DataFrame(
        {
            "ts_code": "600000.SH",
            "trade_date": dates,
            "open": close - 0.05,
            "high": close + 0.20,
            "low": close - 0.20,
            "close": close,
            "pre_close": pre_close,
            "continuous_close": close * 2.0,
            "volume_shares": np.linspace(1_000_000, 2_000_000, periods),
            "amount_yuan": np.linspace(10_000_000, 30_000_000, periods),
            "turnover_rate_f": np.linspace(0.5, 2.0, periods),
            "total_mv": np.linspace(1e6, 2e6, periods),
            "limit_status": 0,
        }
    )


def test_slot_return_keeps_rejected_orders_as_cash_and_bounds_unresolved() -> None:
    labels = pd.DataFrame(
        {
            "status": ["closed", "entry_limit_up", "unresolved_exit"],
            "entered": [True, False, True],
            "net_return_pct": [4.5, np.nan, np.nan],
        }
    )

    result = slot_returns(labels)

    assert result.tolist() == pytest.approx([4.5, 0.0, -100.0])


def test_universal_features_do_not_change_when_future_rows_change() -> None:
    bars = _bars()
    signal_position = 65
    original = compute_universal_features(bars).iloc[signal_position]
    changed = bars.copy()
    future = changed.index > signal_position
    changed.loc[future, ["high", "close", "continuous_close", "volume_shares", "amount_yuan"]] *= 100
    mutated = compute_universal_features(changed).iloc[signal_position]

    columns = [
        "return_60",
        "ma20_slope_5",
        "volume_vs_prior5",
        "downside_volatility_20",
        "s1_count_10",
    ]
    assert mutated[columns].tolist() == pytest.approx(original[columns].tolist())


def test_prior_five_volume_ratio_excludes_signal_day_volume() -> None:
    bars = _bars(20)
    bars.loc[19, "volume_shares"] = 100_000_000

    features = compute_universal_features(bars)
    expected = bars.loc[19, "volume_shares"] / bars.loc[14:18, "volume_shares"].mean()

    assert features.loc[19, "volume_vs_prior5"] == pytest.approx(expected)


def test_feature_batch_keeps_stocks_and_dates_unique() -> None:
    first = _bars().assign(ts_code="600000.SH")
    second = _bars().assign(
        ts_code="000001.SZ",
        continuous_close=lambda frame: frame.continuous_close * 10,
    )

    result = compute_feature_batch(pd.concat([first, second], ignore_index=True))

    assert len(result) == len(first) + len(second)
    assert not result[["ts_code", "trade_date"]].duplicated().any()
    first_return = result.loc[
        result.ts_code.eq("600000.SH") & result.trade_date.eq(first.trade_date.iloc[-1]),
        "return_60",
    ].iloc[0]
    second_return = result.loc[
        result.ts_code.eq("000001.SZ") & result.trade_date.eq(second.trade_date.iloc[-1]),
        "return_60",
    ].iloc[0]
    assert second_return == pytest.approx(first_return)


def test_neutral_targets_use_date_terciles_and_leave_each_stock_out() -> None:
    rows = []
    for size in (1.0, 2.0, 3.0):
        for liquidity in (10.0, 20.0, 30.0):
            for outcome in (0.0, 2.0):
                rows.append(
                    {
                        "trade_date": pd.Timestamp("2026-01-05"),
                        "industry": "A",
                        "total_mv": size,
                        "liquidity": liquidity,
                        "slot_return": outcome,
                    }
                )
    frame = pd.DataFrame(rows)

    result = attach_neutral_targets(frame)

    assert result["size_tercile"].nunique() == 3
    assert result["liquidity_tercile"].nunique() == 3
    assert result["strict_excess"].tolist() == pytest.approx([-2.0, 2.0] * 9)
    expected_market = frame.slot_return - (frame.slot_return.sum() - frame.slot_return) / (len(frame) - 1)
    assert result["market_excess"].tolist() == pytest.approx(expected_market.tolist())
    expected_industry = frame.slot_return - (frame.slot_return.sum() - frame.slot_return) / (len(frame) - 1)
    assert result["industry_excess"].tolist() == pytest.approx(expected_industry.tolist())


def test_research_feature_merge_is_point_in_time_and_keyed_by_industry() -> None:
    day = pd.Timestamp("2026-01-05")
    base = pd.DataFrame(
        {
            "ts_code": ["600000.SH", "000001.SZ"],
            "trade_date": [day, day],
            "industry": ["I1", "I2"],
        }
    )
    b1 = pd.DataFrame(
        {
            "ts_code": ["600000.SH"],
            "trade_date": [day],
            "j_value": [12.0],
            "max_volume_ratio_30d_in_5d": [2.5],
            "signal_volume_ratio_vs_prior_5": [0.8],
            "impulse_gain_pct": [20.0],
            "up_down_volume_ratio": [1.8],
            "retracement_ratio": [0.3],
            "pullback_volume_ratio": [0.6],
        }
    )
    brick = pd.DataFrame(
        {
            "ts_code": ["000001.SZ"],
            "trade_date": [day],
            "brick_value": [3.0],
            "strength": [0.9],
        }
    )
    industry = pd.DataFrame(
        {
            "trade_date": [day, day],
            "index_code": ["I1", "I2"],
            "industry_excess_return_5d": [0.1, -0.2],
        }
    )

    result = merge_research_features(base, b1=b1, brick=brick, industry=industry)

    assert result.loc[result.ts_code.eq("600000.SH"), "j_value"].iloc[0] == 12.0
    assert result.loc[result.ts_code.eq("000001.SZ"), "brick_strength"].iloc[0] == 0.9
    assert result.loc[result.ts_code.eq("000001.SZ"), "industry_excess_return_5d"].iloc[0] == -0.2
    assert not result[["ts_code", "trade_date"]].duplicated().any()


def test_build_year_panel_reuses_labels_and_preserves_one_row_per_event(tmp_path) -> None:
    codes = [f"60000{index}.SH" for index in range(6)]
    bar_frames = []
    for index, code in enumerate(codes):
        bar_frames.append(
            _bars().assign(
                ts_code=code,
                total_mv=float((index // 2) + 1),
                turnover_rate_f=float((index % 3) + 1),
            )
        )
    all_bars = pd.concat(bar_frames, ignore_index=True)
    signal_date = all_bars.trade_date.max()
    labels = pd.DataFrame(
        {
            "ts_code": codes,
            "signal_date": signal_date,
            "status": "closed",
            "entered": True,
            "net_return_pct": np.arange(6, dtype=float),
            "period": "retrospective_test",
            "industry": "I1",
            "liquidity": [10.0, 20.0, 30.0, 10.0, 20.0, 30.0],
            "event_id": [f"{code}:event" for code in codes],
        }
    )
    label_path = tmp_path / "labels.parquet"
    labels.to_parquet(label_path, index=False)

    class FakeRepository:
        def __init__(self, bars: pd.DataFrame) -> None:
            self.bars = bars
            self.connection = duckdb.connect()

        def load_standard_bars(self, start, end, ts_codes):
            dates = pd.to_datetime(self.bars.trade_date).dt.date
            return self.bars.loc[
                self.bars.ts_code.isin(ts_codes) & dates.between(start, end)
            ].copy()

    repo = FakeRepository(all_bars)
    industry = pd.DataFrame(
        {
            "trade_date": [signal_date.date()],
            "index_code": ["I1"],
            "universe_id": ["mainboard"],
            "feature_version": ["industry.sw_l1.v1"],
            "data_signature": ["test"],
            "member_count": [6],
            "payload_json": ['{"industry_excess_return_5d": 0.1}'],
            "quality_json": ["{}"],
        }
    )
    repo.connection.register("industry_state_daily", industry)

    result = build_year_panel(repo, label_glob=label_path, year=2025, batch_size=3)

    assert len(result) == 6
    assert not result[["ts_code", "trade_date"]].duplicated().any()
    assert set(["slot_return", "industry_excess", "strict_excess", "return_60"]).issubset(result)
    assert result["industry_excess_return_5d"].eq(0.1).all()
