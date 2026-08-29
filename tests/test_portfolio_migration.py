import sqlite3

from scripts.migrate_portfolio_v2 import migrate_database


def test_portfolio_v2_migration_repairs_names_types_nav_and_placeholders(tmp_path):
    database = tmp_path / "portfolio.sqlite"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE portfolio_positions (
            id INTEGER PRIMARY KEY, code TEXT, name TEXT, type TEXT, category TEXT,
            cost REAL, quantity REAL, unit TEXT, tag2 TEXT, tag3 TEXT,
            created_at TEXT, updated_at TEXT);
        CREATE TABLE portfolio_targets (category TEXT PRIMARY KEY, target_pct REAL);
        CREATE TABLE daily_k (
            code TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL,
            volume REAL, amount REAL, pct_chg REAL, turnover REAL,
            PRIMARY KEY(code,date));
        CREATE TABLE portfolio_tag_pool (level TEXT, name TEXT, PRIMARY KEY(level,name));
        INSERT INTO portfolio_positions VALUES
            (1,'002833','华夏新锦绣灵活配置混合A','基金','',3.0315,5901.3,'份','','',NULL,NULL),
            (2,'515050','5GETF','股票','',1.527,7400,'股','','',NULL,NULL),
            (3,'','可用资金','现金及存款','',1,100,'股','','',NULL,NULL);
        INSERT INTO portfolio_targets VALUES ('股票',50),('基金',15),('黄金',15),('现金及存款',20),
            ('权益',50),('固收',15),('商品',15),('现金',20);
        INSERT INTO daily_k VALUES
            ('002833','2026-08-13',2.9053,2.9053,2.9053,2.9053,0,0,0,0),
            ('002833','2026-08-14',18.08,18.08,18.08,18.08,5.877471754111438e-39,5.877471754111438e-39,NULL,NULL),
            ('515050','2026-08-14',1.045,1.045,1.045,1.045,5.877471754111438e-39,5.877471754111438e-39,NULL,NULL);
        """
    )
    connection.commit()

    result = migrate_database(connection)

    fund = connection.execute(
        "SELECT name,type,category,unit,tag2,tag3 FROM portfolio_positions WHERE code='002833'"
    ).fetchone()
    etf = connection.execute(
        "SELECT name,type,category,unit FROM portfolio_positions WHERE code='515050'"
    ).fetchone()
    cash_unit = connection.execute(
        "SELECT unit FROM portfolio_positions WHERE name='可用资金'"
    ).fetchone()[0]

    assert fund == ("华夏新锦绣混合A", "基金", "境内", "份", "灵活配置", "多行业")
    assert etf == ("华夏中证5G通信主题ETF", "ETF", "境内", "份")
    assert cash_unit == "元"
    assert connection.execute("SELECT nav FROM fund_nav WHERE code='002833'").fetchone()[0] == 2.9053
    assert connection.execute("SELECT COUNT(*) FROM daily_k WHERE volume>0 AND volume<1").fetchone()[0] == 0
    assert {row[0] for row in connection.execute("SELECT category FROM portfolio_targets")} == {
        "股票", "基金", "黄金", "现金及存款"
    }
    assert result["migrated_nav_rows"] == 1
    assert result["deleted_placeholder_rows"] == 2
    connection.close()
