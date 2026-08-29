import sqlite3

import pytest

from core import portfolio


@pytest.fixture
def portfolio_db(tmp_path, monkeypatch):
    database = tmp_path / "portfolio.sqlite"
    monkeypatch.setattr(portfolio, "DB", database)
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE daily_k (
            code TEXT NOT NULL,
            date TEXT NOT NULL,
            open REAL,
            high REAL,
            low REAL,
            close REAL,
            volume REAL,
            amount REAL,
            pct_chg REAL,
            turnover REAL,
            PRIMARY KEY (code, date)
        );
        """
    )
    connection.close()
    portfolio.init_tables()
    return database


def test_fund_position_uses_fund_nav_instead_of_same_code_stock_price(portfolio_db):
    connection = sqlite3.connect(portfolio_db)
    connection.execute(
        "INSERT INTO portfolio_positions (code,name,type,category,cost,quantity,unit) VALUES (?,?,?,?,?,?,?)",
        ("002833", "华夏新锦绣混合A", "基金", "境内", 3.0315, 5901.3, "份"),
    )
    connection.execute(
        "INSERT INTO daily_k VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("002833", "2026-08-14", 18.08, 18.08, 18.08, 18.08, 100, 1808, None, None),
    )
    connection.execute(
        "INSERT INTO fund_nav (code,date,nav) VALUES (?,?,?)",
        ("002833", "2026-08-13", 2.9053),
    )
    connection.commit()
    connection.close()

    result = portfolio.get_portfolio()
    position = result["positions"][0]

    assert position["close"] == pytest.approx(2.9053)
    assert position["market_value"] == pytest.approx(17145.05)
    assert position["pnl_pct"] == pytest.approx(-4.16)


def test_startup_migration_does_not_reclassify_future_suspended_same_code_stock_bar(portfolio_db):
    connection = sqlite3.connect(portfolio_db)
    connection.execute(
        "INSERT INTO portfolio_positions (code,name,type,category,cost,quantity,unit) VALUES (?,?,?,?,?,?,?)",
        ("002833", "华夏新锦绣混合A", "基金", "境内", 3.0315, 5901.3, "份"),
    )
    connection.execute(
        "INSERT INTO daily_k VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("002833", "2026-08-14", 18.46, 18.46, 18.46, 18.46, 0, 0, 0, 0),
    )
    connection.commit()
    connection.close()

    portfolio.init_tables()

    connection = sqlite3.connect(portfolio_db)
    assert connection.execute(
        "SELECT close FROM daily_k WHERE code='002833' AND date='2026-08-14'"
    ).fetchone() == (18.46,)
    assert connection.execute(
        "SELECT nav FROM fund_nav WHERE code='002833' AND date='2026-08-14'"
    ).fetchone() is None
    connection.close()


def test_targets_use_position_type_and_group_etf_with_stock(portfolio_db):
    connection = sqlite3.connect(portfolio_db)
    positions = [
        ("600000", "股票", "股票", 10, 10, "股"),
        ("515050", "ETF", "ETF", 1, 100, "份"),
        ("000001", "基金", "基金", 1, 100, "份"),
        ("AU9999", "黄金", "黄金", 10, 10, "克"),
        ("", "现金", "现金及存款", 1, 100, "元"),
    ]
    for code, name, asset_type, cost, quantity, unit in positions:
        connection.execute(
            "INSERT INTO portfolio_positions (code,name,type,category,cost,quantity,unit) VALUES (?,?,?,?,?,?,?)",
            (code, name, asset_type, "", cost, quantity, unit),
        )
        if code and asset_type != "基金":
            connection.execute(
                "INSERT INTO daily_k VALUES (?,?,?,?,?,?,?,?,?,?)",
                (code, "2026-08-13", cost, cost, cost, cost, 100, 1000, None, None),
            )
        elif asset_type == "基金":
            connection.execute("INSERT INTO fund_nav VALUES (?,?,?)", (code, "2026-08-13", cost))
    connection.commit()
    connection.close()

    targets = {row["category"]: row for row in portfolio.get_portfolio()["targets"]}

    assert set(targets) == {"股票", "基金", "黄金", "现金及存款"}
    assert targets["股票"]["actual_pct"] == 40.0
    assert targets["基金"]["actual_pct"] == 20.0
    assert targets["黄金"]["actual_pct"] == 20.0
    assert targets["现金及存款"]["actual_pct"] == 20.0


def test_market_value_curve_forward_fills_prices_and_includes_cash(portfolio_db):
    connection = sqlite3.connect(portfolio_db)
    connection.executemany(
        "INSERT INTO portfolio_positions (code,name,type,category,cost,quantity,unit) VALUES (?,?,?,?,?,?,?)",
        [
            ("600000", "股票", "股票", "", 10, 1, "股"),
            ("000001", "基金", "基金", "", 1, 10, "份"),
            ("", "现金", "现金及存款", "", 1, 100, "元"),
        ],
    )
    connection.executemany(
        "INSERT INTO daily_k VALUES (?,?,?,?,?,?,?,?,?,?)",
        [
            ("600000", "2026-08-11", 10, 10, 10, 10, 100, 1000, None, None),
            ("600000", "2026-08-13", 12, 12, 12, 12, 100, 1200, None, None),
        ],
    )
    connection.executemany(
        "INSERT INTO fund_nav VALUES (?,?,?)",
        [("000001", "2026-08-12", 2), ("000001", "2026-08-13", 3)],
    )
    connection.commit()
    connection.close()

    result = portfolio.get_market_value_curve(days=10)

    assert result["basis"] == "current_positions"
    assert result["data"] == [
        {"date": "2026-08-11", "value": 120.0},
        {"date": "2026-08-12", "value": 130.0},
        {"date": "2026-08-13", "value": 142.0},
    ]


@pytest.mark.parametrize(
    ("asset_type", "unit"),
    [("股票", "股"), ("ETF", "份"), ("基金", "份"), ("黄金", "克"), ("现金及存款", "元")],
)
def test_default_unit_matches_asset_type(asset_type, unit):
    assert portfolio.default_unit_for_type(asset_type) == unit
