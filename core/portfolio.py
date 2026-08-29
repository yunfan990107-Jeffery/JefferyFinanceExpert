"""Portfolio storage, valuation, allocation targets, and market-value history."""

from bisect import bisect_right
import sqlite3
from pathlib import Path


DB = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"
TARGET_DEFAULTS = {"股票": 50.0, "基金": 15.0, "黄金": 15.0, "现金及存款": 20.0}
LEGACY_TARGET_MAP = {"权益": "股票", "固收": "基金", "商品": "黄金", "现金": "现金及存款"}
FUND_NAV_MIGRATION_KEY = "fund_nav_separated_v2"


def _conn():
    return sqlite3.connect(str(DB))


def default_unit_for_type(asset_type: str) -> str:
    return {"ETF": "份", "基金": "份", "黄金": "克", "现金及存款": "元"}.get(asset_type, "股")


def _table_exists(connection: sqlite3.Connection, table: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def _migrate_embedded_fund_nav(connection: sqlite3.Connection) -> None:
    """Move rows written by the old fund sync out of the stock K-line table."""
    if not _table_exists(connection, "daily_k"):
        return
    fund_codes = [
        row[0]
        for row in connection.execute(
            "SELECT DISTINCT code FROM portfolio_positions WHERE type='基金' AND code!=''"
        ).fetchall()
    ]
    if not fund_codes:
        return
    placeholders = ",".join("?" for _ in fund_codes)
    nav_predicate = (
        f"code IN ({placeholders}) AND open=high AND high=low AND low=close "
        "AND volume=0 AND amount=0 AND pct_chg=0 AND turnover=0"
    )
    connection.execute(
        f"INSERT OR IGNORE INTO fund_nav(code,date,nav) "
        f"SELECT code,date,close FROM daily_k WHERE {nav_predicate}",
        fund_codes,
    )
    connection.execute(f"DELETE FROM daily_k WHERE {nav_predicate}", fund_codes)


def _normalize_targets(connection: sqlite3.Connection) -> None:
    current = dict(connection.execute("SELECT category,target_pct FROM portfolio_targets").fetchall())
    for legacy, replacement in LEGACY_TARGET_MAP.items():
        if replacement not in current and legacy in current:
            connection.execute(
                "INSERT OR REPLACE INTO portfolio_targets VALUES (?,?)",
                (replacement, current[legacy]),
            )
    connection.executemany(
        "INSERT OR IGNORE INTO portfolio_targets VALUES (?,?)", TARGET_DEFAULTS.items()
    )
    connection.executemany(
        "DELETE FROM portfolio_targets WHERE category=?", ((name,) for name in LEGACY_TARGET_MAP)
    )


def init_tables():
    connection = _conn()
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS portfolio_positions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT, name TEXT NOT NULL,
            type TEXT NOT NULL, category TEXT NOT NULL,
            cost REAL, quantity REAL, unit TEXT DEFAULT '股',
            tag2 TEXT DEFAULT '', tag3 TEXT DEFAULT '',
            created_at TEXT, updated_at TEXT);
        CREATE TABLE IF NOT EXISTS portfolio_targets (
            category TEXT PRIMARY KEY, target_pct REAL);
        CREATE TABLE IF NOT EXISTS fund_nav (
            code TEXT NOT NULL, date TEXT NOT NULL, nav REAL NOT NULL,
            PRIMARY KEY (code, date));
        CREATE TABLE IF NOT EXISTS portfolio_schema_meta (
            key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """
    )
    for column in ("tag2", "tag3"):
        try:
            connection.execute(
                f"ALTER TABLE portfolio_positions ADD COLUMN {column} TEXT DEFAULT ''"
            )
        except sqlite3.OperationalError:
            pass
    migration_done = connection.execute(
        "SELECT 1 FROM portfolio_schema_meta WHERE key=?", (FUND_NAV_MIGRATION_KEY,)
    ).fetchone()
    if not migration_done:
        _migrate_embedded_fund_nav(connection)
        connection.execute(
            "INSERT INTO portfolio_schema_meta(key,value) VALUES (?,date('now'))",
            (FUND_NAV_MIGRATION_KEY,),
        )
    _normalize_targets(connection)
    connection.commit()
    connection.close()


def _price_rows(connection: sqlite3.Connection, code: str, asset_type: str, limit: int = 2):
    if not code:
        return []
    if asset_type == "基金":
        return connection.execute(
            "SELECT date,nav FROM fund_nav WHERE code=? ORDER BY date DESC LIMIT ?",
            (code, limit),
        ).fetchall()
    return connection.execute(
        "SELECT date,close FROM daily_k WHERE code=? ORDER BY date DESC LIMIT ?",
        (code, limit),
    ).fetchall()


def _target_category(asset_type: str) -> str:
    return "股票" if asset_type == "ETF" else asset_type


def get_portfolio():
    connection = _conn()
    positions = []
    rows = connection.execute(
        "SELECT id,code,name,type,category,cost,quantity,unit,tag2,tag3 "
        "FROM portfolio_positions ORDER BY type, code"
    ).fetchall()
    for pid, code, name, asset_type, category, cost, quantity, unit, tag2, tag3 in rows:
        prices = _price_rows(connection, code, asset_type)
        close = prices[0][1] if prices else (cost or 0)
        previous = prices[1][1] if len(prices) >= 2 else None
        day_change = (
            round((close - previous) / previous * 100, 2)
            if close is not None and previous and previous > 0
            else 0
        )
        quantity = quantity or 0
        market_value = quantity * (close if close is not None else (cost or 0))
        pnl_pct = (close - cost) / cost * 100 if cost and cost > 0 and close is not None else 0
        positions.append(
            {
                "id": pid,
                "code": code,
                "name": name,
                "type": asset_type,
                "category": category,
                "cost": cost,
                "quantity": quantity,
                "unit": unit or default_unit_for_type(asset_type),
                "tag2": tag2 or "",
                "tag3": tag3 or "",
                "close": close,
                "market_value": round(market_value, 2),
                "pnl_pct": round(pnl_pct, 2),
                "day_change": day_change,
            }
        )

    total_value = sum(position["market_value"] for position in positions)
    total_cost = sum((position["quantity"] or 0) * (position["cost"] or 0) for position in positions)
    targets = connection.execute(
        "SELECT category,target_pct FROM portfolio_targets ORDER BY rowid"
    ).fetchall()
    deviations = []
    for category, target_pct in targets:
        category_value = sum(
            position["market_value"]
            for position in positions
            if _target_category(position["type"]) == category
        )
        actual_pct = round(category_value / total_value * 100, 1) if total_value else 0
        deviations.append(
            {
                "category": category,
                "target_pct": target_pct,
                "actual_pct": actual_pct,
                "diff": round(actual_pct - target_pct, 1),
            }
        )
    connection.close()
    total_pnl = total_value - total_cost
    return {
        "positions": positions,
        "targets": deviations,
        "summary": {
            "total_value": round(total_value, 2),
            "total_cost": round(total_cost, 2),
            "total_pnl": round(total_pnl, 2),
            "total_pnl_pct": round(total_pnl / total_cost * 100, 2) if total_cost else 0,
        },
    }


def get_market_value_curve(type_filter: str = "全部", days: int = 90) -> dict:
    """Return historical market value of today's quantities, not investment performance."""
    connection = _conn()
    rows = connection.execute(
        "SELECT code,type,cost,quantity FROM portfolio_positions"
    ).fetchall()
    if type_filter != "全部":
        rows = [row for row in rows if row[1] == type_filter or (type_filter == "股票" and row[1] == "ETF")]
    if not rows:
        connection.close()
        return {"data": [], "basis": "current_positions"}

    price_series = []
    all_dates = set()
    for code, asset_type, cost, quantity in rows:
        if not code:
            price_series.append(([], [], cost or 0, quantity or 0))
            continue
        if asset_type == "基金":
            history = connection.execute(
                "SELECT date,nav FROM fund_nav WHERE code=? ORDER BY date", (code,)
            ).fetchall()
        else:
            history = connection.execute(
                "SELECT date,close FROM daily_k WHERE code=? ORDER BY date", (code,)
            ).fetchall()
        dates = [row[0] for row in history]
        prices = [row[1] for row in history]
        all_dates.update(dates)
        price_series.append((dates, prices, cost or 0, quantity or 0))
    connection.close()

    selected_dates = sorted(all_dates)[-max(1, days):]
    result = []
    for current_date in selected_dates:
        total = 0.0
        for dates, prices, fallback, quantity in price_series:
            index = bisect_right(dates, current_date) - 1
            price = prices[index] if index >= 0 else fallback
            total += quantity * (price if price is not None else fallback)
        result.append({"date": current_date, "value": round(total, 2)})
    return {"data": result, "basis": "current_positions"}


def attribution(position: dict, linked_judgment: dict | None) -> dict:
    """Separate judgment quality from execution quality for one position."""
    pnl_pct = float(position.get("pnl_pct") or 0)
    if not linked_judgment:
        return {
            "judgment_correct": None,
            "judgment_score": None,
            "execution_quality": "无关联",
            "pnl_pct": pnl_pct,
            "note": "该持仓未关联投资判断，暂时无法完成判断归因。",
        }

    actual_result = str(linked_judgment.get("actual_result") or "").strip()
    judgment_correct = actual_result in {"正确", "部分"}
    confidence = min(100.0, max(0.0, float(linked_judgment.get("confidence") or 0))) / 100
    actual = 1.0 if judgment_correct else 0.0
    judgment_score = round((1 - (confidence - actual) ** 2) * 100, 2)

    if judgment_correct:
        execution_quality = "好" if pnl_pct >= 0 else "执行问题"
    else:
        execution_quality = "幸运" if pnl_pct > 0 else "一致"

    return {
        "judgment_correct": judgment_correct,
        "judgment_score": judgment_score,
        "execution_quality": execution_quality,
        "pnl_pct": pnl_pct,
        "note": f"判断{actual_result or '结果未知'}，持仓收益率 {pnl_pct:.2f}%。",
    }


def portfolio_attribution(positions: list[dict], judgments: dict[str, dict]) -> dict:
    """Aggregate judgment and execution attribution for a portfolio."""
    details = []
    execution_summary: dict[str, int] = {}
    scores = []

    for position in positions:
        judgment_id = position.get("linked_judgment_id")
        result = attribution(position, judgments.get(judgment_id) if judgment_id else None)
        details.append(result)
        quality = result["execution_quality"]
        execution_summary[quality] = execution_summary.get(quality, 0) + 1
        if result["judgment_score"] is not None:
            scores.append(result["judgment_score"])

    return {
        "total_positions": len(positions),
        "with_link": len(scores),
        "without_link": len(positions) - len(scores),
        "avg_judgment_score": round(sum(scores) / len(scores), 2) if scores else None,
        "execution_summary": execution_summary,
        "details": details,
    }
