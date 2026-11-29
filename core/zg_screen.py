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
from core.quant.factors import compute_factor_by_ref

DB = Path(__file__).resolve().parent.parent / "data" / "market_data.sqlite"

MAIN_BOARD_PREFIXES = ("600", "601", "603", "605", "000", "001", "002", "003")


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
    """Apply the global main-board and non-ST screening universe.

    ``total_mv`` is retained in the signature for API compatibility but no
    longer participates in stock selection.
    """
    del total_mv
    return is_main_board_stock(code, name)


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


def _to_factor_bars(code: str, frame: pd.DataFrame) -> pd.DataFrame:
    """Convert the screener's daily frame to the canonical factor schema."""
    close = pd.to_numeric(frame["close"], errors="coerce")
    bars = pd.DataFrame(
        {
            "ts_code": str(code),
            "trade_date": frame["date"],
            "open": pd.to_numeric(frame["open"], errors="coerce"),
            "high": pd.to_numeric(frame["high"], errors="coerce"),
            "low": pd.to_numeric(frame["low"], errors="coerce"),
            "close": close,
            "pre_close": close.shift(1),
            "volume_shares": pd.to_numeric(frame["volume"], errors="coerce"),
        },
        index=frame.index,
    )
    if not bars.empty:
        bars.loc[bars.index[0], "pre_close"] = bars.loc[bars.index[0], "close"]
    for column in ("open", "high", "low", "close"):
        bars[f"continuous_{column}"] = bars[column]
    return bars


def _screen_bool(value: object) -> bool:
    """Treat nullable or missing factor checks as failed, never as truthy."""
    return False if pd.isna(value) else bool(value)


# ═══════════════════════════════════════════════════════════════════
# 8 个策略筛选器
# ═══════════════════════════════════════════════════════════════════

def screen_B1(code: str, df: Optional[pd.DataFrame] = None) -> Dict:
    """结构化 B1 v3：第一波主升后缩量回踩的 B1 信号。"""
    df = _resolve_klines(code, df)
    if df is None:
        return {"hit": False, "score": 0, "details": "数据不足"}
    row = compute_factor_by_ref("zg.b1.v3", _to_factor_bars(code, df)).iloc[-1]
    up_down_ratio = pd.to_numeric(row.get("up_down_volume_ratio"), errors="coerce")
    checks = {
        "基础B1四项": _screen_bool(row["strict_hit_4_of_4"]),
        "缩量小阳线": _screen_bool(row["small_positive_candle"])
        and _screen_bool(row["signal_volume_contracted"]),
        "前10日无S1": _screen_bool(row["no_s1_previous_10"]),
        "第一波主升结构": _screen_bool(row["impulse_structure_passed"]),
        "阳量优势": bool(np.isfinite(up_down_ratio) and up_down_ratio >= 1.2),
        "缩量回踩结构": _screen_bool(row["pullback_structure_passed"]),
    }
    passed = sum(1 for v in checks.values() if v)
    score = pd.to_numeric(row.get("score_0_100"), errors="coerce")
    return {
        "hit": _screen_bool(row["entry_hit"]),
        "score": round(float(score), 1) if np.isfinite(score) else 0.0,
        "details": f"结构 {passed}/{len(checks)}",
        "checks": checks,
    }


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
    """独立双上五 v2：当日放量真上穿 MA5 的反转信号。"""
    df = _resolve_klines(code, df)
    if df is None:
        return {"hit": False, "score": 0, "details": "数据不足"}
    row = compute_factor_by_ref(
        "price_volume.double_up_five.v2",
        _to_factor_bars(code, df),
    ).iloc[-1]
    checks = {
        "当日真上穿MA5": _screen_bool(row["crossed_ma5_today"]),
        "成交量大于此前5日均量": _screen_bool(row["volume_expansion"]),
        "阳线": _screen_bool(row["bullish_candle"]),
        "收盘突破昨日高点": _screen_bool(row["break_previous_high"]),
        "强势收盘位置": bool(
            pd.to_numeric(row["close_location_value"], errors="coerce") >= 0.70
        ),
        "上影线可控": bool(
            pd.to_numeric(row["upper_shadow_ratio"], errors="coerce") <= 0.30
        ),
        "当日涨幅1%~5%": bool(
            1.0
            <= pd.to_numeric(row["daily_return_pct"], errors="coerce")
            <= 5.0
        ),
        "距离MA5不超过3%": bool(
            0.0
            < pd.to_numeric(row["distance_to_ma5_pct"], errors="coerce")
            <= 3.0
        ),
    }
    passed = sum(checks.values())
    score = pd.to_numeric(row.get("score_0_100"), errors="coerce")
    return {
        "hit": _screen_bool(row["entry_hit"]),
        "score": round(float(score), 1) if np.isfinite(score) else 0.0,
        "details": f"反转质量 {passed}/{len(checks)}",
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
