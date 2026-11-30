"""行情与财务数据获取 —— AkShare + SQLite 本地缓存。

缓存策略：按日缓存；当日已有则走缓存（不重复请求外部 API）。
未安装 akshare 或网络不可用时降级返回空/缓存。
"""
from __future__ import annotations
import json
import logging
import sqlite3
import warnings
from datetime import date, datetime, timedelta
from math import isfinite
from numbers import Number
from pathlib import Path

import pandas as pd

from .config import config

logger = logging.getLogger(__name__)

# ── 缓存路径 ────────────────────────────────────────────────────
CACHE_DIR = Path(__file__).resolve().parent.parent / "data"
CACHE_DB = CACHE_DIR / "market_data.sqlite"

# 抑制 akshare 的 FutureWarning / 网络异常噪音
warnings.filterwarnings("ignore", category=FutureWarning)
warnings.filterwarnings("ignore", message=".*urllib3.*")


def _ensure_cache_dir() -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)


def _get_conn() -> sqlite3.Connection:
    _ensure_cache_dir()
    conn = sqlite3.connect(str(CACHE_DB))
    conn.row_factory = sqlite3.Row
    return conn


def _init_cache_tables() -> None:
    conn = _get_conn()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS price_cache (
            code TEXT PRIMARY KEY,
            price REAL,
            pe REAL,
            pb REAL,
            name TEXT,
            updated TEXT
        );
        CREATE TABLE IF NOT EXISTS kline_cache (
            code TEXT,
            date TEXT,
            open REAL,
            high REAL,
            low REAL,
            close REAL,
            volume REAL,
            PRIMARY KEY (code, date)
        );
        CREATE TABLE IF NOT EXISTS fundamentals_cache (
            code TEXT,
            indicator TEXT,
            value TEXT,
            updated TEXT,
            PRIMARY KEY (code, indicator)
        );
        CREATE TABLE IF NOT EXISTS news_cache (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            keyword TEXT,
            title TEXT,
            source TEXT,
            time TEXT,
            url TEXT,
            fetched TEXT
        );
    """)
    conn.commit()
    conn.close()


# ── AkShare 延迟导入 ────────────────────────────────────────────

_ak = None


def _get_ak():
    global _ak
    if _ak is None:
        try:
            import akshare as ak_mod
            _ak = ak_mod
        except ImportError:
            pass
    return _ak


# ── 公开接口 ────────────────────────────────────────────────────

def get_price(code: str) -> dict:
    """获取股票最新价与估值。

    Returns:
        {"code": str, "price": float, "pe": float|None, "pb": float|None, "name": str}
        失败返回 {"code": code, "price": None, "error": str}
    """
    today_str = date.today().isoformat()

    # 1. 查缓存（当日）
    conn = _get_conn()
    row = conn.execute(
        "SELECT * FROM price_cache WHERE code = ? AND updated = ?",
        (code, today_str),
    ).fetchone()
    if row:
        conn.close()
        return {"code": code, "price": row["price"], "pe": row["pe"],
                "pb": row["pb"], "name": row["name"]}

    # 2. 调 AkShare
    ak = _get_ak()
    if ak is None:
        conn.close()
        return {"code": code, "price": None, "error": "akshare 未安装"}

    try:
        df = ak.stock_zh_a_spot_em()
        row = df[df["代码"] == code]
        if row.empty:
            conn.close()
            return {"code": code, "price": None, "error": f"未找到代码 {code}"}
        r = row.iloc[0]
        price = float(r["最新价"]) if pd.notna(r.get("最新价")) else None
        pe = float(r["市盈率-动态"]) if pd.notna(r.get("市盈率-动态")) else None
        pb = float(r["市净率"]) if pd.notna(r.get("市净率")) else None
        name = str(r["名称"]) if pd.notna(r.get("名称")) else ""

        # 写入缓存
        conn.execute(
            "INSERT OR REPLACE INTO price_cache VALUES (?,?,?,?,?,?)",
            (code, price, pe, pb, name, today_str),
        )
        conn.commit()
        conn.close()
        return {"code": code, "price": price, "pe": pe, "pb": pb, "name": name}
    except Exception as e:
        conn.close()
        return {"code": code, "price": None, "error": str(e)}


def _kline_payload(data: list[dict], source_id: str) -> dict:
    return {
        "data": data,
        "source_id": source_id,
        "source_category": "structured_market_data",
        "as_of": str(data[-1].get("date") or "") if data else "",
        "fetched_at": datetime.now().astimezone(),
    }


def get_kline_with_source(code: str, days: int = 300) -> dict:
    """获取日K线数据（优先本地 SQLite daily_k 表，毫秒级）。

    Returns:
        [{date, open, high, low, close, volume}, ...]  按日期升序。
    """
    today = date.today()
    start = today - timedelta(days=days + 10)

    # 1) 优先查本地全量 K 线库 daily_k（秒出）
    conn = _get_conn()
    try:
        rows = conn.execute(
            "SELECT date, open, high, low, close, volume FROM daily_k "
            "WHERE code = ? AND date >= ? ORDER BY date",
            (code, start.isoformat()),
        ).fetchall()
        if len(rows) >= min(days, 5):
            conn.close()
            return _kline_payload([_kline_row_to_dict(r) for r in rows[-days:]], "daily_k")
    except sqlite3.OperationalError:
        pass  # daily_k 表尚未构建，跳过

    # 2) 回退到旧缓存 kline_cache
    rows = conn.execute(
        "SELECT * FROM kline_cache WHERE code = ? AND date >= ? ORDER BY date",
        (code, start.isoformat()),
    ).fetchall()
    if len(rows) >= min(days, 200):
        conn.close()
        return _kline_payload([_kline_row_to_dict(r) for r in rows[-days:]], "kline_cache")

    # 3) 调 AkShare（兜底）
    ak = _get_ak()
    if ak is None:
        conn.close()
        data = [_kline_row_to_dict(r) for r in rows]
        return _kline_payload(data, "kline_cache" if data else "no_upstream")

    fetched_from_akshare = False
    try:
        df = ak.stock_zh_a_hist(
            symbol=code, period="daily",
            start_date=start.strftime("%Y%m%d"),
            end_date=today.strftime("%Y%m%d"),
            adjust="qfq",
        )
        for _, r in df.iterrows():
            d = str(r["日期"])[:10]
            conn.execute(
                "INSERT OR REPLACE INTO kline_cache VALUES (?,?,?,?,?,?,?)",
                (code, d, float(r["开盘"]), float(r["最高"]),
                 float(r["最低"]), float(r["收盘"]), float(r["成交量"])),
            )
        conn.commit()
        fetched_from_akshare = not df.empty
    except Exception as exc:
        logger.warning("AkShare kline fetch failed for %s: %s", code, type(exc).__name__)
    finally:
        conn.close()

    # 返回缓存（含刚写入的 AkShare 数据）
    conn2 = _get_conn()
    rows2 = conn2.execute(
        "SELECT * FROM kline_cache WHERE code = ? AND date >= ? ORDER BY date",
        (code, start.isoformat()),
    ).fetchall()
    conn2.close()
    data = [_kline_row_to_dict(r) for r in rows2[-days:]]
    source_id = "akshare_stock_zh_a_hist" if fetched_from_akshare and data else (
        "kline_cache" if data else "no_upstream"
    )
    return _kline_payload(data, source_id)


def get_kline(code: str, days: int = 300) -> list[dict]:
    """Backward-compatible kline data-only API."""
    return get_kline_with_source(code, days)["data"]


def get_long_stock_kline(code: str, calendar_days: int) -> list[dict]:
    """Use the local raw stock history for higher-period charts when available."""
    from duckdb import Error
    from core.quant.config import DEFAULT_DB_PATH
    from core.quant.data.repository import QuantRepository

    if len(code) == 6 and code.isdigit() and DEFAULT_DB_PATH.is_file():
        exchange = "SH" if code.startswith("6") else "SZ" if code.startswith(("0", "3")) else "BJ"
        end = date.today()
        try:
            repository = QuantRepository(DEFAULT_DB_PATH, read_only=True)
            try:
                bars = read_raw_stock_kline(repository, f"{code}.{exchange}", end, calendar_days)
            finally:
                repository.close()
        except Error as exc:
            logger.warning("Long K-line cache unavailable for %s: %s", code, type(exc).__name__)
        else:
            start = (end - timedelta(days=calendar_days)).isoformat()
            quotes = [bar for bar in bars if bar["date"] >= start]
            if quotes:
                return quotes
    return get_kline(code, days=calendar_days)


def read_raw_stock_kline(repository, ts_code: str, end: date, limit: int) -> list[dict]:
    from core.quant_quote_reader import load_raw_stock_bars

    bars = load_raw_stock_bars(repository, ts_code, end, limit)
    cols = ["trade_date", "open", "high", "low", "close", "vol"]
    quotes = bars[cols].replace([float("inf"), float("-inf")], None).dropna()
    return quotes.assign(trade_date=quotes.trade_date.dt.strftime("%Y-%m-%d")).rename(
        columns={"trade_date": "date", "vol": "volume"}
    ).sort_values("date").to_dict("records")


def aggregate_kline(rows: list[dict], period: str) -> list[dict]:
    """Group OHLCV by exchange-local date. The last bar can be in progress."""
    freq = {"week": "W-FRI", "month": "M"}[period]
    if not rows:
        return []
    bars = pd.DataFrame(rows).sort_values("date")
    groups = pd.DatetimeIndex(bars["date"]).to_period(freq)
    return bars.groupby(groups).agg(
        date=("date", "last"),
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
    ).to_dict("records")


def _kline_row_to_dict(row) -> dict:
    return {
        "date": row["date"], "open": row["open"], "high": row["high"],
        "low": row["low"], "close": row["close"], "volume": row["volume"],
    }


def get_fundamentals(code: str) -> dict:
    """获取关键财务指标。

    Returns:
        {"code": str, "indicators": {指标名: 值, ...}}
    """
    today_str = date.today().isoformat()

    # 1. 查缓存
    conn = _get_conn()
    rows = conn.execute(
        "SELECT * FROM fundamentals_cache WHERE code = ? AND updated = ?",
        (code, today_str),
    ).fetchall()
    if rows:
        conn.close()
        return {"code": code, "indicators": {r["indicator"]: r["value"] for r in rows}}

    # 2. 调 AkShare
    ak = _get_ak()
    if ak is None:
        conn.close()
        return {"code": code, "indicators": {}}

    try:
        df = ak.stock_financial_indicators_ths(symbol=code)
        # 取最新一期数据
        latest = df.iloc[-1] if not df.empty else None
        if latest is not None:
            key_map = {
                "净资产收益率": "ROE", "净利润率": "net_margin",
                "资产负债率": "debt_ratio", "营业总收入": "revenue",
                "归母净利润": "net_profit",
            }
            for cn_name, en_key in key_map.items():
                if cn_name in df.columns and pd.notna(latest.get(cn_name)):
                    val = str(latest[cn_name])
                    conn.execute(
                        "INSERT OR REPLACE INTO fundamentals_cache VALUES (?,?,?,?)",
                        (code, en_key, val, today_str),
                    )
            conn.commit()
    except Exception:
        pass
    finally:
        conn.close()

    conn2 = _get_conn()
    rows2 = conn2.execute(
        "SELECT * FROM fundamentals_cache WHERE code = ? AND updated = ?",
        (code, today_str),
    ).fetchall()
    conn2.close()
    return {"code": code, "indicators": {r["indicator"]: r["value"] for r in rows2}}


def get_financial_history(code: str, periods: int = 12) -> dict:
    """获取最近若干报告期的关键财务指标，按报告期由近到远返回。"""
    symbols = _financial_symbols(code)
    if symbols is None:
        return {"as_of": "", "periods": []}
    analysis_symbol, balance_symbol = symbols
    ak = _get_ak()
    if ak is None:
        return {"as_of": "", "periods": []}

    try:
        frame = ak.stock_financial_analysis_indicator_em(
            symbol=analysis_symbol,
            indicator="按报告期",
        )
    except Exception as exc:
        logger.warning(
            "AkShare financial history fetch failed for %s: %s",
            analysis_symbol,
            type(exc).__name__,
        )
        return {"as_of": "", "periods": []}
    if frame is None or frame.empty:
        return {"as_of": "", "periods": []}

    period_sources = [
        frame[column]
        for column in ("REPORT_DATE", "报告期", "报告日期", "日期")
        if column in frame.columns
    ]
    if not isinstance(frame.index, pd.RangeIndex):
        period_sources.append(pd.Series(frame.index, index=frame.index))

    field_candidates = {
        "roe": ("ROEJQ", "ROE_DILUTED"),
        "net_margin": ("XSJLL", "NET_PROFIT_RATIO"),
        "debt_ratio": ("ZCFZL",),
        "revenue": ("TOTALOPERATEREVE",),
        "net_profit": ("PARENTNETPROFIT",),
    }
    debt_ratio_by_period: dict[str, float | None] = {}
    use_balance_sheet = "ZCFZL" not in frame.columns
    if use_balance_sheet:
        try:
            balance_frame = ak.stock_balance_sheet_by_report_em(symbol=balance_symbol)
        except Exception as exc:
            logger.warning(
                "AkShare balance sheet fetch failed for %s: %s",
                balance_symbol,
                type(exc).__name__,
            )
        else:
            debt_ratio_by_period = _balance_debt_ratios(balance_frame)

    rows = []
    for position, (_, row) in enumerate(frame.iterrows()):
        period = next(
            (
                candidate
                for source in period_sources
                if (candidate := _normalise_report_period(source.iloc[position]))
            ),
            "",
        )
        item = {"period": period}
        for target, candidates in field_candidates.items():
            if target == "debt_ratio" and use_balance_sheet:
                value = debt_ratio_by_period.get(period)
            else:
                value = _first_financial_value(row, candidates)
            item[target] = value
        rows.append(item)

    if period_sources:
        rows.sort(key=lambda item: item["period"], reverse=True)
    rows = rows[:max(0, periods)]
    return {"as_of": rows[0]["period"] if rows else "", "periods": rows}


def _financial_symbols(code: str) -> tuple[str, str] | None:
    clean = code.strip().upper().replace(".", "")
    for prefix in ("SH", "SZ", "BJ"):
        if clean.startswith(prefix):
            clean = clean[2:]
            break
    for suffix in ("SH", "SZ", "BJ"):
        if clean.endswith(suffix):
            clean = clean[:-2]
            break
    if len(clean) != 6 or not clean.isdigit():
        return None
    market = "BJ" if clean.startswith("920") else {
        "6": "SH", "0": "SZ", "3": "SZ", "4": "BJ", "8": "BJ"
    }.get(clean[0])
    return (f"{clean}.{market}", f"{market}{clean}") if market else None


def _first_financial_value(row: pd.Series, candidates: tuple[str, ...]):
    for column in candidates:
        if column not in row.index:
            continue
        value = row.get(column)
        if value is None or pd.isna(value):
            continue
        return value.item() if hasattr(value, "item") else value
    return None


def _balance_debt_ratios(frame: pd.DataFrame | None) -> dict[str, float | None]:
    if frame is None or frame.empty:
        return {}
    ratios: dict[str, float | None] = {}
    for _, row in frame.iterrows():
        period = _normalise_report_period(row.get("REPORT_DATE"))
        if not period:
            continue
        liabilities = _finite_financial_number(row.get("TOTAL_LIABILITIES"))
        assets = _finite_financial_number(row.get("TOTAL_ASSETS"))
        ratio = (
            None
            if liabilities is None or assets in {None, 0.0}
            else liabilities * 100 / assets
        )
        if period not in ratios or ratios[period] is None:
            ratios[period] = ratio
    return ratios


def _finite_financial_number(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if isfinite(parsed) else None


def _normalise_report_period(value) -> str:
    if value is None or pd.isna(value) or isinstance(value, Number):
        return ""
    parsed = pd.to_datetime(value, errors="coerce")
    if pd.notna(parsed):
        return parsed.date().isoformat()
    return ""


def get_news(keyword: str, limit: int = 20) -> list[dict]:
    """获取相关新闻（调用 AkShare stock_news_em）。

    Returns:
        [{title, source, time, url}, ...]
    """
    today_str = date.today().isoformat()

    # 1. 查缓存
    conn = _get_conn()
    rows = conn.execute(
        "SELECT * FROM news_cache WHERE keyword = ? AND fetched = ? ORDER BY id DESC LIMIT ?",
        (keyword, today_str, limit),
    ).fetchall()
    if len(rows) >= min(limit, 5):
        conn.close()
        return [{"title": r["title"], "source": r["source"],
                 "time": r["time"], "url": r["url"]} for r in rows]

    # 2. 调 AkShare
    ak = _get_ak()
    if ak is None:
        conn.close()
        return []

    try:
        df = ak.stock_news_em(stock=keyword)
        for _, r in df.head(limit).iterrows():
            conn.execute(
                "INSERT INTO news_cache (keyword, title, source, time, url, fetched) VALUES (?,?,?,?,?,?)",
                (keyword, str(r.get("标题", "")), str(r.get("来源", "")),
                 str(r.get("发布时间", "")), str(r.get("新闻链接", "")), today_str),
            )
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()

    conn2 = _get_conn()
    rows2 = conn2.execute(
        "SELECT * FROM news_cache WHERE keyword = ? AND fetched = ? ORDER BY id DESC LIMIT ?",
        (keyword, today_str, limit),
    ).fetchall()
    conn2.close()
    return [{"title": r["title"], "source": r["source"],
             "time": r["time"], "url": r["url"]} for r in rows2]


# ── 初始化 ──────────────────────────────────────────────────────


# ── P2 兜底源：Baostock ────────────────────────────────────────

_bs = None


def _get_bs():
    global _bs
    if _bs is None:
        try:
            import baostock as bs
            bs.login()
            _bs = bs
        except Exception:
            pass
    return _bs


def _bs_get_price(code: str) -> dict | None:
    """Baostock 兜底取价。"""
    bs = _get_bs()
    if bs is None:
        return None
    try:
        # 补齐交易所前缀：sz=000001, sh=600519
        full_code = f"sz.{code}" if code.startswith(("0", "3")) else f"sh.{code}"
        rs = bs.query_history_k_data_plus(
            full_code, "date,close", start_date=(date.today() - timedelta(days=5)).strftime("%Y-%m-%d"),
            end_date=date.today().strftime("%Y-%m-%d"), frequency="d", adjustflag="2",
        )
        rows = []
        while rs.next():
            rows.append(rs.get_row_data())
        bs.logout()
        if rows and rows[-1][1]:
            return {"code": code, "price": float(rows[-1][1]), "pe": None, "pb": None, "name": code}
    except Exception:
        pass
    return None


def _bs_get_kline(code: str, days: int = 300) -> list[dict] | None:
    """Baostock 兜底取 K 线。"""
    bs = _get_bs()
    if bs is None:
        return None
    try:
        full_code = f"sz.{code}" if code.startswith(("0", "3")) else f"sh.{code}"
        start = (date.today() - timedelta(days=days + 10)).strftime("%Y-%m-%d")
        rs = bs.query_history_k_data_plus(
            full_code, "date,open,high,low,close,volume",
            start_date=start, end_date=date.today().strftime("%Y-%m-%d"),
            frequency="d", adjustflag="2",
        )
        rows = []
        while rs.next():
            rows.append(rs.get_row_data())
        bs.logout()
        return [
            {"date": r[0], "open": float(r[1]), "high": float(r[2]),
             "low": float(r[3]), "close": float(r[4]), "volume": float(r[5])}
            for r in rows if r[4]
        ]
    except Exception:
        return None


# ── P2 数据质量校验 ────────────────────────────────────────────

def _validate_price_result(result: dict) -> dict:
    """校验 get_price 返回值，坏数据标 _stale。"""
    price = result.get("price")
    if price is not None:
        if not isinstance(price, (int, float)) or price <= 0:
            result["price"] = None
            result["_stale"] = True
            result["_warning"] = f"价格异常({price})，已标记为无效"
    return result


def _validate_kline_result(rows: list[dict]) -> list[dict]:
    """校验 K 线数据：过滤掉 close <= 0 的行。"""
    return [r for r in rows if isinstance(r.get("close"), (int, float)) and r["close"] > 0]


# ── P2 缓存健壮：取 stale 缓存兜底 ─────────────────────────────

def _get_stale_price_cache(code: str) -> dict | None:
    """取最近一次缓存（不要求当日）。"""
    conn = _get_conn()
    row = conn.execute(
        "SELECT * FROM price_cache WHERE code = ? ORDER BY updated DESC LIMIT 1", (code,)
    ).fetchone()
    conn.close()
    if row:
        return {
            "code": code, "price": row["price"], "pe": row["pe"],
            "pb": row["pb"], "name": row["name"], "_stale": True,
        }
    return None


# ── 重连 Baostock（每次调用后 bs.logout() 会断开） ──────────────

_bs_logged_in = False


def _bs_ensure_login():
    global _bs_logged_in
    if not _bs_logged_in:
        try:
            import baostock as bs_mod
            bs_mod.login()
            _bs_logged_in = True
        except Exception:
            pass


# ── 更新 get_price 接入兜底 ────────────────────────────────────

# 保存原始实现的引用
_get_price_original = get_price


def get_price(code: str) -> dict:  # noqa: F811 (redefine intentionally)
    """获取股票最新价（AkShare → Baostock → stale cache 三级兜底）。"""
    result = _get_price_original(code)

    # 校验
    result = _validate_price_result(result)

    # 如果 AkShare 失败，试 Baostock
    if result.get("price") is None and "error" in result:
        bs_result = _bs_get_price(code)
        if bs_result and bs_result.get("price"):
            return _validate_price_result(bs_result)

        # 取 stale 缓存兜底
        stale = _get_stale_price_cache(code)
        if stale:
            return stale

    return result


def search_stock(q: str) -> list[dict]:
    """按名称或代码模糊搜索股票，最多返回 10 条。"""
    conn = _get_conn()
    try:
        rows = conn.execute(
            "SELECT code, name FROM stock_list WHERE name LIKE ? OR code LIKE ? LIMIT 10",
            (f"%{q}%", f"%{q}%"),
        ).fetchall()
        return [{"code": r[0], "name": r[1]} for r in rows]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


# ── 概念板块查询接口 ──────────────────────────────────────────────


def get_stock_concepts(code: str) -> list[dict]:
    """查询指定股票所属的概念板块。

    Returns:
        [{concept_code, concept_name}, ...]
    """
    conn = _get_conn()
    rows = conn.execute(
        "SELECT concept_code, concept_name FROM stock_concept WHERE code=?",
        (code,),
    ).fetchall()
    conn.close()
    return [{"concept_code": r["concept_code"], "concept_name": r["concept_name"]}
            for r in rows]


def get_concept_stocks(concept_code: str) -> list[str]:
    """查询指定概念板块的成分股代码列表。"""
    conn = _get_conn()
    rows = conn.execute(
        "SELECT code FROM stock_concept WHERE concept_code=?",
        (concept_code,),
    ).fetchall()
    conn.close()
    return [r["code"] for r in rows]


def get_concept_kline(concept_code: str, days: int = 60) -> list[dict]:
    """获取概念板块日K线。"""
    conn = _get_conn()
    start = (date.today() - timedelta(days=days + 10)).isoformat()
    rows = conn.execute(
        "SELECT * FROM concept_kline WHERE code=? AND date>=? ORDER BY date",
        (concept_code, start),
    ).fetchall()
    conn.close()
    return [_kline_row_to_dict(r) for r in rows[-days:]]


def get_concept_fund_flow(concept_code: str = "", limit: int = 30) -> list[dict]:
    """获取概念板块资金流向（最新 N 条）。concept_code 为空则返回全部。"""
    conn = _get_conn()
    if concept_code:
        rows = conn.execute(
            "SELECT * FROM concept_fund_flow WHERE code=? ORDER BY date DESC LIMIT ?",
            (concept_code, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM concept_fund_flow ORDER BY net DESC LIMIT ?",
            (limit,),
        ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


_init_cache_tables()
