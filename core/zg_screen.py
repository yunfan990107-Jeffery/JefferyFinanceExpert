"""Z 哥策略筛选器 — 每只股票返回 (通过, 评分, 详情标签)

所有筛选器接收 6 位股票代码，返回 dict:
  {"hit": bool, "score": number, "details": str}

集成到 sync_daily.py 做预计算，或 API 层做实时查询。
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd
import numpy as np
import sqlite3
from typing import Dict, Optional

from core.zg_indicators import (
    white_line, yellow_line, calc_kdj, calc_macd,
    calc_brick, brick_signal, calc_deep_v, deep_v_signal,
    trend_status, calc_oamv, oamv_status,
)
from core.zg_config import (
    B1_J_THRESHOLD, B1_LOOKBACK,
    BRICK_STRONG_RATIO,
)
from core.quant.factors import compute_factor_by_ref

DB = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"

MAIN_BOARD_PREFIXES = ("600", "601", "603", "605", "000", "001", "002", "003")
MIN_SCREEN_MARKET_CAP = 20_000_000_000.0


def is_main_board_stock(code: str, name: str = "") -> bool:
    """Return whether a security belongs to the tradable non-ST A-share main board."""
    normalized = str(code).strip().lower()
    for exchange in ("sh", "sz"):
        if normalized.startswith(exchange):
            normalized = normalized[len(exchange):]
            break
    return (
        len(normalized) == 6
        and normalized.isdigit()
        and normalized.startswith(MAIN_BOARD_PREFIXES)
        and "ST" not in str(name).upper()
    )


def is_screening_eligible_stock(code: str, name: str, total_mv: object) -> bool:
    """Apply the global main-board, non-ST and market-cap screening universe."""
    try:
        market_cap = float(total_mv)
    except (TypeError, ValueError):
        return False
    return (
        is_main_board_stock(code, name)
        and np.isfinite(market_cap)
        and market_cap > MIN_SCREEN_MARKET_CAP
    )


def _resolve_total_market_cap(code: str, frame: pd.DataFrame) -> float:
    """Resolve total market cap from caller metadata, falling back to stock_list."""
    try:
        value = float(frame.attrs.get("total_mv", 0) or 0)
    except (TypeError, ValueError):
        value = 0.0
    if np.isfinite(value) and value > 0:
        return value

    conn = sqlite3.connect(str(DB))
    try:
        row = conn.execute(
            "SELECT total_mv FROM stock_list "
            "WHERE REPLACE(REPLACE(REPLACE(LOWER(code),'sh',''),'sz',''),'bj','')=? "
            "LIMIT 1",
            (str(code).strip().lower().removeprefix("sh").removeprefix("sz"),),
        ).fetchone()
    except sqlite3.Error:
        return 0.0
    finally:
        conn.close()
    try:
        value = float(row[0]) if row and row[0] is not None else 0.0
    except (TypeError, ValueError):
        return 0.0
    return value if np.isfinite(value) else 0.0


def _load_klines(code: str, days: int = 300) -> Optional[pd.DataFrame]:
    """从 daily_k 加载日K线"""
    conn = sqlite3.connect(str(DB))
    try:
        table_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(daily_k)").fetchall()
        }
        columns = ["date", "open", "high", "low", "close", "volume"]
        columns.extend(
            column
            for column in ("amount", "pct_chg", "turnover")
            if column in table_columns
        )
        rows = conn.execute(
            f"SELECT {', '.join(columns)} FROM daily_k "
            "WHERE code=? ORDER BY date",
            (code,),
        ).fetchall()
    finally:
        conn.close()
    if len(rows) < 60:
        return None
    return pd.DataFrame(rows, columns=columns)


def _resolve_klines(
    code: str,
    df: Optional[pd.DataFrame],
    days: int = 300,
) -> Optional[pd.DataFrame]:
    """Use a caller-provided frame, otherwise preserve legacy DB loading."""
    frame = df if df is not None else _load_klines(code, days)
    if frame is None or len(frame) < 60:
        return None
    if frame.attrs.get("_zg_canonical_frame") is True:
        return frame
    if "date" not in frame.columns:
        return None
    try:
        prepared = frame.copy()
        prepared["date"] = pd.to_datetime(prepared["date"], errors="raise")
    except (TypeError, ValueError):
        return None
    return prepared.sort_values("date", kind="stable").reset_index(drop=True)


# ═══════════════════════════════════════════════════════════════════
# 8 个策略筛选器
# ═══════════════════════════════════════════════════════════════════

def screen_B1(code: str, df: Optional[pd.DataFrame] = None) -> Dict:
    """B1 v2：严格四项 + 缩量小阳线 + 前 10 日无 S1。"""
    df = _resolve_klines(code, df)
    if df is None:
        return {"hit": False, "score": 0, "details": "数据不足"}
    factor_bars = pd.DataFrame(
        {
            "ts_code": str(code),
            "trade_date": df["date"],
            "open": df["open"].astype(float),
            "close": df["close"].astype(float),
            "pre_close": df["close"].astype(float).shift(1),
            "volume_shares": df["volume"].astype(float),
            "continuous_open": df["open"].astype(float),
            "continuous_high": df["high"].astype(float),
            "continuous_low": df["low"].astype(float),
            "continuous_close": df["close"].astype(float),
        }
    )
    factor_bars.loc[0, "pre_close"] = factor_bars.loc[0, "close"]
    row = compute_factor_by_ref("zg.b1.v2", factor_bars).iloc[-1]
    checks = {
        "双线多头(白>黄)": bool(row["white_above_yellow"]),
        f"KDJ超卖(J<{B1_J_THRESHOLD})": bool(row["j_below_16"]),
        "价在黄线上方": bool(row["close_above_yellow"]),
        "近5日出现过倍量(>2.4x)": bool(row["volume_spike_2_4x"]),
        "缩量小阳线": bool(row["small_positive_candle"])
        and bool(row["volume_contracts"]),
        "前10日无S1": bool(row["no_s1_previous_10"]),
    }
    passed = sum(1 for v in checks.values() if v)
    return {"hit": passed == len(checks), "score": passed, "details": f"{passed}/6"}


def screen_Brick(code: str, df: Optional[pd.DataFrame] = None) -> Dict:
    """形态红砖 瑜伽裤 — 绿转强红 + 站上黄线"""
    df = _resolve_klines(code, df)
    if df is None:
        return {"hit": False, "score": 0, "details": "数据不足"}
    h, l, c = df["high"], df["low"], df["close"]
    yl_v = float(yellow_line(c).iloc[-1])
    bs = brick_signal(h, l, c, yl_v)
    return {
        "hit": bs.get("strong", False),
        "score": round(bs.get("strength", 0) * 100, 1),
        "details": bs.get("tag", ""),
    }


def screen_B1_Loose(code: str, df: Optional[pd.DataFrame] = None) -> Dict:
    """规则B1宽松版 — J<20 + 双线多头"""
    df = _resolve_klines(code, df)
    if df is None:
        return {"hit": False, "score": 0, "details": "数据不足"}
    c, h, l = df["close"], df["high"], df["low"]
    L = len(df) - 1
    wl = white_line(c)
    yl = yellow_line(c)
    kdj = calc_kdj(h, l, c)
    j = float(kdj["J"].iloc[L])
    checks = {
        "双线多头": float(wl.iloc[L]) > float(yl.iloc[L]),
        "J<20": j < 20,
        "价在黄线上": float(c.iloc[L]) > float(yl.iloc[L]),
    }
    p = sum(1 for v in checks.values() if v)
    return {"hit": p >= 2, "score": p, "details": f"{p}/3"}


def screen_WeeklyB1(code: str, df: Optional[pd.DataFrame] = None) -> Dict:
    """周线B1 — 周K线 J<13 + 价在黄线上方"""
    df = _resolve_klines(code, df, 500)
    if df is None or len(df) < 100:
        return {"hit": False, "score": 0, "details": "数据不足"}
    # 从日K降采样到周K，不修改调用方共享的日线frame。
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    df.set_index("date", inplace=True)
    weekly = df.resample("W").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()
    if len(weekly) < 30:
        return {"hit": False, "score": 0, "details": "数据不足"}
    h, l, c = weekly["high"], weekly["low"], weekly["close"]
    wl = white_line(c)
    yl = yellow_line(c)
    kdj = calc_kdj(h, l, c)
    L = len(weekly) - 1
    j = float(kdj["J"].iloc[L])
    checks = {
        "周J<13": j < 13,
        "价在周黄线上": float(c.iloc[L]) > float(yl.iloc[L]),
        "白线在黄线上": float(wl.iloc[L]) > float(yl.iloc[L]),
    }
    p = sum(1 for v in checks.values() if v)
    return {"hit": p >= 2, "score": p, "details": f"{p}/3"}


def screen_B2(code: str, df: Optional[pd.DataFrame] = None) -> Dict:
    """规则B2 — 趋势确认机 + 涨幅 + J<55"""
    df = _resolve_klines(code, df)
    if df is None:
        return {"hit": False, "score": 0, "details": "数据不足"}
    c, h, l, v = df["close"], df["high"], df["low"], df["volume"]
    L = len(df) - 1
    wl = white_line(c)
    yl = yellow_line(c)
    kdj = calc_kdj(h, l, c)
    j = float(kdj["J"].iloc[L])
    zf = (float(c.iloc[L]) - float(c.iloc[L - 1])) / float(c.iloc[L - 1]) * 100
    v_ratio = float(v.iloc[L]) / v.rolling(5).mean().iloc[L] if v.rolling(5).mean().iloc[L] > 0 else 0
    checks = {
        "趋势多头": float(wl.iloc[L]) > float(yl.iloc[L]),
        "J<55": j < 55,
        "涨幅≥4%": zf >= 4,
        "放量(>1.5x)": v_ratio >= 1.5,
        "上影线可控": (float(h.iloc[L]) - float(c.iloc[L])) / max(float(h.iloc[L]) - float(l.iloc[L]), 0.01) < 0.5,
    }
    p = sum(1 for v in checks.values() if v)
    return {"hit": p >= 3, "score": p, "details": f"{p}/5"}


def screen_Tepu(code: str, df: Optional[pd.DataFrame] = None) -> Dict:
    """规则Tepu 平台突破 — 65日平台整理 + 突破确认 + 趋势"""
    df = _resolve_klines(code, df, 400)
    if df is None:
        return {"hit": False, "score": 0, "details": "数据不足"}
    L = len(df) - 1
    c, h, l = df["close"], df["high"], df["low"]
    wl = white_line(c)
    yl = yellow_line(c)
    close_v = float(c.iloc[L])
    # 近65日最高价和最低价
    hh_65 = h.tail(65).max()
    ll_65 = l.tail(65).min()
    platform_range = (hh_65 - ll_65) / ll_65 * 100 if ll_65 > 0 else 100
    # 是否是平台整理（<15%振幅）
    is_platform = platform_range < 15
    # 突破：收盘价接近65日最高价（<3%距离）
    near_high = (hh_65 - close_v) / hh_65 * 100 < 3 if hh_65 > 0 else False
    # 趋势确认
    trend_ok = float(wl.iloc[L]) > float(yl.iloc[L])
    checks = {
        "平台整理(65日<15%振幅)": is_platform,
        "突破65日高点(3%距离)": near_high,
        "趋势多头": trend_ok,
    }
    p = sum(1 for v in checks.values() if v)
    return {"hit": p >= 2, "score": p, "details": f"{p}/3"}


def screen_PinBar(code: str, df: Optional[pd.DataFrame] = None) -> Dict:
    """单针 探底 — 随机指标 + 下影线 > 3 * (上影线+实体)"""
    df = _resolve_klines(code, df)
    if df is None:
        return {"hit": False, "score": 0, "details": "数据不足"}
    c, o, h, l = df["close"], df["open"], df["high"], df["low"]
    L = len(df) - 1
    close_v = float(c.iloc[L])
    open_v = float(o.iloc[L])
    high_v = float(h.iloc[L])
    low_v = float(l.iloc[L])
    body = abs(close_v - open_v)
    upper_wick = high_v - max(close_v, open_v)
    lower_wick = min(close_v, open_v) - low_v
    # 下影线条件
    is_pin = lower_wick > 3 * max(upper_wick, body, 0.01)
    # KDJ低位
    kdj = calc_kdj(h, l, c)
    j = float(kdj["J"].iloc[L])
    j_low = j < 20
    checks = {
        "下影线(>3倍上影线+实体)": is_pin,
        "KDJ低位(J<20)": j_low,
    }
    p = sum(1 for v in checks.values() if v)
    return {"hit": p >= 2, "score": p, "details": f"{p}/2"}


def screen_DoubleUpFive(code: str, df: Optional[pd.DataFrame] = None) -> Dict:
    """双上五：近期价量上穿 MA5，涨停记录仅作为信号加分。"""
    df = _resolve_klines(code, df)
    if df is None or len(df) < 65:
        return {"hit": False, "score": 0, "details": "数据不足"}
    if "turnover" not in df.columns:
        return {"hit": False, "score": 0, "details": "换手率数据缺失"}

    close = pd.to_numeric(df["close"], errors="coerce")
    volume = pd.to_numeric(df["volume"], errors="coerce")
    turnover = pd.to_numeric(df["turnover"], errors="coerce")
    required_tail = pd.concat(
        [close.tail(65), volume.tail(5), turnover.tail(5)],
        ignore_index=True,
    )
    if required_tail.isna().any() or not np.isfinite(required_tail.to_numpy()).all():
        return {"hit": False, "score": 0, "details": "关键数据缺失"}

    ma5 = close.rolling(5).mean()
    volume_ma5 = volume.rolling(5).mean()
    turnover_ma5 = turnover.rolling(5).mean()
    crossed_ma5 = (close > ma5) & (close.shift(1) <= ma5.shift(1))

    derived_pct_chg = close.pct_change(fill_method=None) * 100
    if "pct_chg" in df.columns:
        reported_pct_chg = pd.to_numeric(df["pct_chg"], errors="coerce")
        effective_pct_chg = reported_pct_chg.where(
            np.isfinite(reported_pct_chg), derived_pct_chg
        )
    else:
        effective_pct_chg = derived_pct_chg
    total_market_cap = _resolve_total_market_cap(code, df)

    hard_checks = {
        "近5日上穿MA5": bool(crossed_ma5.tail(5).any()),
        "当前站稳MA5": bool(close.iloc[-1] > ma5.iloc[-1]),
        "成交量大于5日均量": bool(volume.iloc[-1] > volume_ma5.iloc[-1]),
        "总市值大于200亿元": bool(
            total_market_cap > MIN_SCREEN_MARKET_CAP
        ),
        "换手率大于5%且高于5日均值": bool(
            turnover.iloc[-1] > 5.0 and turnover.iloc[-1] > turnover_ma5.iloc[-1]
        ),
    }
    limit_up_bonus = bool((effective_pct_chg.tail(10) >= 9.8).any())
    checks = {
        **hard_checks,
        "近10日出现涨停（加分）": limit_up_bonus,
    }
    hard_passed = sum(hard_checks.values())
    bonus_score = int(limit_up_bonus)
    return {
        "hit": hard_passed == len(hard_checks),
        "score": hard_passed + bonus_score,
        "details": f"{hard_passed}/{len(hard_checks)} · 涨停加分 {bonus_score}/1",
        "checks": checks,
    }


# ═══════════════════════════════════════════════════════════════════
# 注册表
# ═══════════════════════════════════════════════════════════════════

SCREENERS: Dict[str, callable] = {
    "B1": screen_B1,
    "红砖": screen_Brick,
    "B1宽松": screen_B1_Loose,
    "B2": screen_B2,
    "单针": screen_PinBar,
    "双上五": screen_DoubleUpFive,
}
