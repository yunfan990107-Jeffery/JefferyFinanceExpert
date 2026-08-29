"""Repair portfolio metadata and separate fund NAVs from stock K-lines.

The migration is intentionally idempotent.  ``migrate_database`` does not
commit so callers can wrap it in their own transaction (and tests can use an
in-memory or temporary database safely).
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.portfolio import (  # noqa: E402
    FUND_NAV_MIGRATION_KEY,
    _migrate_embedded_fund_nav,
    _normalize_targets,
)


DB = ROOT / "data" / "market_data.sqlite"


POSITION_METADATA = {
    # Direct stocks
    "601991": ("大唐发电", "股票", "境内", "股", "个股", "公用事业"),
    "601138": ("工业富联", "股票", "境内", "股", "个股", "消费电子零部件及组装"),
    "601318": ("中国平安", "股票", "境内", "股", "个股", "非银金融"),
    "600487": ("亨通光电", "股票", "境内", "股", "个股", "通信线缆及配套"),
    "002466": ("天齐锂业", "股票", "境内", "股", "个股", "有色金属"),
    # Exchange-traded funds
    "515050": ("华夏中证5G通信主题ETF", "ETF", "境内", "份", "主题指数", "通信"),
    "159852": ("软件ETF嘉实", "ETF", "境内", "份", "主题指数", "软件"),
    "560010": ("中证1000ETF广发", "ETF", "境内", "份", "宽基指数", "中证1000"),
    "516190": ("华夏中证文娱传媒ETF", "ETF", "境内", "份", "主题指数", "传媒"),
    "515450": ("红利低波50ETF南方", "ETF", "境内", "份", "红利", "红利低波"),
    "159967": ("创业板成长ETF华夏", "ETF", "境内", "份", "成长", "创业板"),
    # Open-ended funds
    "002833": ("华夏新锦绣混合A", "基金", "境内", "份", "灵活配置", "多行业"),
    "005542": ("前海开源盛鑫混合C", "基金", "境内", "份", "灵活配置", "多行业"),
    "006075": ("博时标普500ETF联接C", "基金", "境外", "份", "宽基指数", "标普500"),
    "007519": ("东方阿尔法优选混合C", "基金", "境内", "份", "主动权益", "多行业"),
    "008163": ("南方标普红利低波50ETF联接A", "基金", "境内", "份", "红利", "红利低波"),
    "016452": ("南方纳斯达克100指数发起(QDII)A", "基金", "境外", "份", "宽基指数", "纳斯达克100"),
    "016531": ("鹏华碳中和主题混合C", "基金", "境内", "份", "主题成长", "碳中和"),
    "017462": ("长城久祥混合C", "基金", "境内", "份", "灵活配置", "多行业"),
    "019370": ("富国久利稳健配置混合E", "基金", "境内", "份", "稳健配置", "多资产"),
    "021457": ("易方达恒生港股通高股息低波动ETF联接发起式A", "基金", "境外", "份", "红利", "港股红利"),
    "023059": ("汇添富沪深300ETF发起式联接A", "基金", "境内", "份", "宽基指数", "沪深300"),
    "023567": ("德邦高端装备混合发起式C", "基金", "境内", "份", "主题成长", "高端装备"),
    "025209": ("永赢先锋半导体智选混合发起C", "基金", "境内", "份", "主题成长", "半导体"),
    # Precious metal position
    "AU9999": ("黄金AU9999", "黄金", "全球", "克", "商品", "黄金"),
}


def _ensure_tables(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS fund_nav (
            code TEXT NOT NULL, date TEXT NOT NULL, nav REAL NOT NULL,
            PRIMARY KEY (code, date))
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS portfolio_tag_pool (
            level TEXT NOT NULL, name TEXT NOT NULL,
            PRIMARY KEY (level, name))
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS portfolio_schema_meta (
            key TEXT PRIMARY KEY, value TEXT NOT NULL)
        """
    )


def _legacy_nav_count(connection: sqlite3.Connection) -> int:
    fund_codes = [
        row[0]
        for row in connection.execute(
            "SELECT DISTINCT code FROM portfolio_positions "
            "WHERE type='基金' AND code!=''"
        )
    ]
    if not fund_codes:
        return 0
    placeholders = ",".join("?" for _ in fund_codes)
    return connection.execute(
        f"SELECT COUNT(*) FROM daily_k WHERE code IN ({placeholders}) "
        "AND open=high AND high=low AND low=close "
        "AND volume=0 AND amount=0 AND pct_chg=0 AND turnover=0",
        fund_codes,
    ).fetchone()[0]


def _repair_position_metadata(connection: sqlite3.Connection) -> int:
    updated = 0
    for code, metadata in POSITION_METADATA.items():
        cursor = connection.execute(
            "UPDATE portfolio_positions "
            "SET name=?,type=?,category=?,unit=?,tag2=?,tag3=? WHERE code=?",
            (*metadata, code),
        )
        updated += cursor.rowcount

    cursor = connection.execute(
        "UPDATE portfolio_positions SET category='境内',unit='元',"
        "tag2='流动性',tag3='现金' WHERE type='现金及存款'"
    )
    updated += cursor.rowcount
    return updated


def _refresh_tag_pool(connection: sqlite3.Connection) -> None:
    level_columns = (("L2", "category"), ("L3", "tag2"), ("L4", "tag3"))
    for level, column in level_columns:
        values = connection.execute(
            f"SELECT DISTINCT {column} FROM portfolio_positions "
            f"WHERE COALESCE({column},'')!=''"
        ).fetchall()
        connection.executemany(
            "INSERT OR IGNORE INTO portfolio_tag_pool(level,name) VALUES (?,?)",
            ((level, row[0]) for row in values),
        )


def migrate_database(connection: sqlite3.Connection) -> dict[str, int]:
    """Apply all portfolio-v2 data repairs using the caller's transaction."""
    _ensure_tables(connection)
    migrated_nav_rows = _legacy_nav_count(connection)
    _migrate_embedded_fund_nav(connection)
    connection.execute(
        "INSERT OR REPLACE INTO portfolio_schema_meta(key,value) VALUES (?,date('now'))",
        (FUND_NAV_MIGRATION_KEY,),
    )

    deleted_placeholder_rows = connection.execute(
        "DELETE FROM daily_k WHERE volume>0 AND volume<1 AND amount>0 AND amount<1"
    ).rowcount
    updated_positions = _repair_position_metadata(connection)
    _normalize_targets(connection)
    _refresh_tag_pool(connection)

    return {
        "migrated_nav_rows": migrated_nav_rows,
        "deleted_placeholder_rows": deleted_placeholder_rows,
        "updated_positions": updated_positions,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", nargs="?", type=Path, default=DB)
    args = parser.parse_args()

    connection = sqlite3.connect(args.database)
    try:
        connection.execute("BEGIN IMMEDIATE")
        result = migrate_database(connection)
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"database integrity check failed: {integrity}")
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()

    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
