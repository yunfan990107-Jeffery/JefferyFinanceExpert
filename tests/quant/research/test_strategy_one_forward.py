from datetime import date

import pandas as pd
import pytest

from core.quant.research.strategy_one_forward import (
    PARITY_COLUMNS,
    assert_candidate_overlap_parity,
    build_forward_cash_panels,
    merge_candidate_repair_window,
)


class _Repository:
    def __init__(self, memberships: pd.DataFrame, *, second_eligible: bool = True) -> None:
        self.memberships = memberships
        self.second_eligible = second_eligible

    def mainboard_security_codes(self) -> list[str]:
        return ["000001.SZ", "600000.SH"]

    def load_standard_bars(self, start, end, codes) -> pd.DataFrame:
        assert codes == ["000001.SZ", "600000.SH"]
        return pd.DataFrame([
            {"ts_code": "000001.SZ", "trade_date": date(2026, 8, 28),
             "is_entry_eligible": True, "is_tradable": True, "continuous_close": 10.0},
            {"ts_code": "600000.SH", "trade_date": date(2026, 8, 28),
             "is_entry_eligible": self.second_eligible, "is_tradable": True,
             "continuous_close": 8.0},
        ])

    def load_industry_membership(self, start, end) -> pd.DataFrame:
        return self.memberships


def test_forward_panel_uses_point_in_time_industry_without_outcome_labels(tmp_path):
    membership = pd.DataFrame([{
        "ts_code": "000001.SZ", "trade_date": date(2026, 8, 28),
        "index_code": "801780.SI",
    }])
    paths = build_forward_cash_panels(
        _Repository(membership), date(2026, 8, 28), date(2026, 8, 28), tmp_path
    )
    panel = pd.read_parquet(paths[2026]).sort_values("ts_code").reset_index(drop=True)
    assert panel.industry.tolist() == ["801780.SI", ""]
    assert panel.strict_excess.isna().all()
    assert len(panel) == 2


def test_forward_panel_excludes_stock_day_not_eligible_for_historical_entry(tmp_path):
    membership = pd.DataFrame(columns=["ts_code", "trade_date", "index_code"])
    paths = build_forward_cash_panels(
        _Repository(membership, second_eligible=False),
        date(2026, 8, 28), date(2026, 8, 28), tmp_path,
    )
    panel = pd.read_parquet(paths[2026])
    assert panel.ts_code.tolist() == ["000001.SZ"]


def test_forward_panel_rejects_overlapping_industry_membership(tmp_path):
    membership = pd.DataFrame([
        {"ts_code": "000001.SZ", "trade_date": date(2026, 8, 28), "index_code": code}
        for code in ("801780.SI", "801790.SI")
    ])
    with pytest.raises(ValueError, match="overlapping"):
        build_forward_cash_panels(
            _Repository(membership), date(2026, 8, 28), date(2026, 8, 28), tmp_path
        )


def test_forward_candidate_overlap_requires_same_stock_days_and_values():
    row = {"ts_code": "000001.SZ", "trade_date": date(2026, 8, 27)}
    row.update({column: False for column in PARITY_COLUMNS})
    row["raw_hit"] = True
    row["technical_score"] = 75.0
    frozen = pd.DataFrame([row])
    assert assert_candidate_overlap_parity(frozen, frozen.copy()) == 1

    changed = frozen.copy()
    changed.loc[0, "technical_score"] = 74.0
    with pytest.raises(AssertionError):
        assert_candidate_overlap_parity(frozen, changed)

    with pytest.raises(AssertionError):
        assert_candidate_overlap_parity(frozen, frozen.iloc[:0])

    inactive = frozen.copy()
    inactive.loc[0, "raw_hit"] = False
    inactive.loc[0, "technical_score"] = float("nan")
    with_unused_score = inactive.copy()
    with_unused_score.loc[0, "technical_score"] = 65.0
    assert assert_candidate_overlap_parity(inactive, with_unused_score) == 1


def test_candidate_repair_replaces_only_requested_historical_window():
    frozen = pd.DataFrame([
        {"ts_code": "000001.SZ", "trade_date": date(2026, 7, 30), "factor_score": 1.0},
        {"ts_code": "000001.SZ", "trade_date": date(2026, 7, 31), "factor_score": None},
        {"ts_code": "000001.SZ", "trade_date": date(2026, 8, 28), "factor_score": None},
    ])
    repaired = pd.DataFrame([
        {"ts_code": "000001.SZ", "trade_date": date(2026, 7, 31), "factor_score": 2.0},
        {"ts_code": "600000.SH", "trade_date": date(2026, 8, 1), "factor_score": 3.0},
        {"ts_code": "600000.SH", "trade_date": date(2026, 8, 28), "factor_score": 4.0},
    ])

    merged = merge_candidate_repair_window(
        frozen,
        repaired,
        date(2026, 7, 31),
        date(2026, 8, 27),
    ).sort_values(["trade_date", "ts_code"]).reset_index(drop=True)

    assert merged.iloc[:3].to_dict(orient="records") == [
        {"ts_code": "000001.SZ", "trade_date": date(2026, 7, 30), "factor_score": 1.0},
        {"ts_code": "000001.SZ", "trade_date": date(2026, 7, 31), "factor_score": 2.0},
        {"ts_code": "600000.SH", "trade_date": date(2026, 8, 1), "factor_score": 3.0},
    ]
    assert merged.iloc[3].ts_code == "000001.SZ"
    assert merged.iloc[3].trade_date == date(2026, 8, 28)
    assert pd.isna(merged.iloc[3].factor_score)


def test_candidate_repair_rejects_duplicate_stock_day_keys():
    duplicate = pd.DataFrame([
        {"ts_code": "000001.SZ", "trade_date": date(2026, 7, 31)},
        {"ts_code": "000001.SZ", "trade_date": date(2026, 7, 31)},
    ])
    with pytest.raises(ValueError, match="duplicate"):
        merge_candidate_repair_window(
            pd.DataFrame(columns=["ts_code", "trade_date"]),
            duplicate,
            date(2026, 7, 31),
            date(2026, 8, 27),
        )
