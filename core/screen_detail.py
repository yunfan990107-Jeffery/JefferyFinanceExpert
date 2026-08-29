"""Presentation-ready Z Ge stock-screen metrics derived from local K-line data."""

from __future__ import annotations

import math

import pandas as pd

from core.zg_indicators import calc_brick, calc_kdj, calc_macd, white_line, yellow_line


_DIMENSION_LABELS = {
    "trend_start": "趋势起点（金叉≤30天）",
    "dual_bull": "双线多头（白>黄）",
    "above_yellow": "价格位于黄线上方",
    "kdj_confirm": "KDJ 金叉确认",
    "muscle": "肌肉特征（≥2 倍量阳）",
    "energy": "能量守恒（阴量<倍量阳）",
    "pressure": "抛压监控（放量阴≤1）",
    "king_volume": "量王阳线",
    "turnover_ok": "换手合理",
    "positive_close": "阳线收盘",
    "ice_volume": "冰点（3 日量<10 日量）",
    "j_oversold": "J 值超卖（<16）",
}


def _round(value: float, digits: int = 2) -> float | None:
    number = float(value)
    return round(number, digits) if math.isfinite(number) else None


def _row(key: str, label: str, value: str | float | int, judgment: str, tone: str) -> dict:
    return {
        "key": key,
        "label": label,
        "value": value,
        "judgment": judgment,
        "tone": tone,
    }


def build_screen_detail(code: str, frame: pd.DataFrame) -> dict:
    """Build deterministic card/detail fields without generating trade advice."""
    if frame is None or len(frame) < 120:
        raise ValueError("screen detail requires at least 120 K-line rows")

    required = {"date", "open", "high", "low", "close", "volume"}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"screen detail missing columns: {', '.join(sorted(missing))}")

    data = frame.copy()
    data["date"] = pd.to_datetime(data["date"], errors="raise")
    data = data.sort_values("date").reset_index(drop=True)
    for column in ("open", "high", "low", "close", "volume"):
        data[column] = pd.to_numeric(data[column], errors="raise")

    close = data["close"]
    open_ = data["open"]
    high = data["high"]
    low = data["low"]
    volume = data["volume"]
    white = white_line(close)
    yellow = yellow_line(close)
    kdj = calc_kdj(high, low, close)
    macd = calc_macd(close)
    brick = calc_brick(high, low, close)

    last = len(data) - 1
    lookback_start = max(0, last - 30)
    close_now = float(close.iloc[last])
    open_now = float(open_.iloc[last])
    white_now = float(white.iloc[last])
    yellow_now = float(yellow.iloc[last])
    k_now = float(kdj["K"].iloc[last])
    d_now = float(kdj["D"].iloc[last])
    j_now = float(kdj["J"].iloc[last])
    dif_now = float(macd["DIF"].iloc[last])
    dea_now = float(macd["DEA"].iloc[last])
    brick_now = brick.iloc[last]

    volume_ma10 = volume.rolling(10, min_periods=1).mean()
    muscle_count = sum(
        float(close.iloc[index]) > float(open_.iloc[index])
        and float(volume.iloc[index]) > float(volume_ma10.iloc[index]) * 1.9
        for index in range(lookback_start, last + 1)
    )
    max_expansion_volume = max(
        (
            float(volume.iloc[index])
            for index in range(lookback_start, last + 1)
            if float(close.iloc[index]) > float(open_.iloc[index])
            and float(volume.iloc[index]) > float(volume_ma10.iloc[index]) * 1.5
        ),
        default=0.0,
    )
    recent_bear_volume = max(
        (
            float(volume.iloc[index])
            for index in range(max(0, last - 4), last + 1)
            if float(close.iloc[index]) < float(open_.iloc[index])
        ),
        default=0.0,
    )
    pressure_count = sum(
        float(close.iloc[index]) < float(open_.iloc[index])
        and float(volume.iloc[index]) > float(volume_ma10.iloc[index]) * 1.3
        for index in range(max(0, last - 4), last + 1)
    )
    recent_20_volume = volume.iloc[max(0, last - 19) : last + 1]
    volume_peak = float(recent_20_volume.max())
    volume_3d = float(volume.iloc[max(0, last - 2) : last + 1].mean())
    volume_10d = float(volume.iloc[max(0, last - 9) : last + 1].mean())
    trend_start = any(
        float(kdj["K"].iloc[index]) > float(kdj["D"].iloc[index])
        and float(kdj["K"].iloc[index - 1]) <= float(kdj["D"].iloc[index - 1])
        for index in range(max(1, lookback_start), last + 1)
    )
    has_king_volume = any(
        float(close.iloc[index]) > float(open_.iloc[index])
        and float(volume.iloc[index]) >= volume_peak * 0.8
        for index in range(max(0, last - 19), last + 1)
    )

    dimension_values = {
        "trend_start": (trend_start, "近 30 日出现 KDJ 金叉" if trend_start else "近 30 日未出现金叉"),
        "dual_bull": (white_now > yellow_now, f"白 {white_now:.2f} / 黄 {yellow_now:.2f}"),
        "above_yellow": (close_now > yellow_now, f"收盘距黄线 {(close_now / yellow_now - 1) * 100:+.1f}%"),
        "kdj_confirm": (k_now > d_now, f"K {k_now:.1f} / D {d_now:.1f}"),
        "muscle": (muscle_count >= 2, f"近 30 日 {muscle_count} 次"),
        "energy": (
            recent_bear_volume < max_expansion_volume if max_expansion_volume > 0 else False,
            "近期阴量未超过倍量阳" if max_expansion_volume > 0 else "未发现倍量阳基准",
        ),
        "pressure": (pressure_count <= 1, f"近 5 日 {pressure_count} 次放量阴"),
        "king_volume": (has_king_volume, "近 20 日存在量王阳线" if has_king_volume else "未出现量王阳线"),
        "turnover_ok": (volume_3d < volume_10d * 2, f"3 日/10 日量 {volume_3d / volume_10d:.2f}"),
        "positive_close": (close_now >= open_now, "阳线" if close_now >= open_now else "阴线"),
        "ice_volume": (volume_3d < volume_10d, f"3 日/10 日量 {volume_3d / volume_10d:.2f}"),
        "j_oversold": (j_now < 16, f"J={j_now:.1f}"),
    }
    dimensions = [
        {
            "key": key,
            "label": _DIMENSION_LABELS[key],
            "passed": bool(passed),
            "value": value,
        }
        for key, (passed, value) in dimension_values.items()
    ]
    passed_dimensions = sum(item["passed"] for item in dimensions)
    quality_score = round(passed_dimensions / len(dimensions) * 100)
    dual_bull = white_now > yellow_now
    above_yellow = close_now > yellow_now
    if passed_dimensions >= 10 and dual_bull and above_yellow:
        status = "重点关注"
    elif passed_dimensions >= 8:
        status = "候选"
    else:
        status = "观察"

    if "pct_chg" in data.columns and pd.notna(data["pct_chg"].iloc[-1]):
        pct_change = float(data["pct_chg"].iloc[-1])
    else:
        pct_change = (close_now / float(close.iloc[-2]) - 1) * 100
    turnover = None
    if "turnover" in data.columns and pd.notna(data["turnover"].iloc[-1]):
        turnover = _round(data["turnover"].iloc[-1])
    change_60d = (close_now / float(close.iloc[-60]) - 1) * 100
    volume_ratio = float(volume.iloc[-1]) / volume_10d if volume_10d else 0.0
    is_red_brick = bool(brick_now["is_red"])
    brick_value = float(brick_now["brick_val"])
    brick_label = f"{'红' if is_red_brick else '绿'}砖 {brick_value:.1f}"
    j_judgment = "极度超卖" if j_now < 16 else "中性" if j_now <= 80 else "偏热"
    macd_judgment = "金叉" if dif_now > dea_now else "死叉"

    metrics = {
        "as_of": data["date"].iloc[-1].date().isoformat(),
        "close": _round(close_now),
        "pct_change": _round(pct_change),
        "white_line": _round(white_now),
        "yellow_line": _round(yellow_now),
        "distance_white_pct": _round((close_now / white_now - 1) * 100),
        "distance_yellow_pct": _round((close_now / yellow_now - 1) * 100),
        "low_60d": _round(low.tail(60).min()),
        "change_60d_pct": _round(change_60d, 1),
        "volume_ratio": _round(volume_ratio),
        "turnover": turnover,
        "k": _round(k_now, 1),
        "d": _round(d_now, 1),
        "j": _round(j_now, 1),
        "macd_dif": _round(dif_now),
        "macd_dea": _round(dea_now),
        "macd": macd_judgment,
        "brick_red": is_red_brick,
        "brick_value": _round(brick_value, 1),
        "brick_label": brick_label,
        "dual_bull": dual_bull,
        "above_yellow": above_yellow,
    }

    summary = " · ".join(
        [
            "白线在黄线上方" if dual_bull else "白线在黄线下方",
            f"收盘距黄线 {metrics['distance_yellow_pct']:+.1f}%",
            f"J={metrics['j']:.1f}（{j_judgment}）",
            brick_label,
        ]
    )
    signal_quality = [
        _row("trend", "多空趋势", "多头" if dual_bull else "空头", "白线高于黄线" if dual_bull else "白线低于黄线", "positive" if dual_bull else "negative"),
        _row("quality_score", "综合质量", quality_score, "优秀" if quality_score >= 80 else "良好" if quality_score >= 65 else "观察", "positive" if quality_score >= 80 else "warning"),
        _row("b1_dimensions", "B1 维度", f"{passed_dimensions}/12", "接近满分" if passed_dimensions >= 10 else "部分满足", "positive" if passed_dimensions >= 10 else "warning"),
        _row("j", "J 值", metrics["j"], j_judgment, "positive" if j_now < 16 else "neutral"),
        _row("macd", "MACD", macd_judgment, "趋势已确认" if macd_judgment == "金叉" else "尚未确认", "positive" if macd_judgment == "金叉" else "warning"),
        _row("brick", "砖型图", brick_label, "强势" if is_red_brick else "整理", "positive" if is_red_brick else "warning"),
    ]
    position = [
        _row("change_60d", "60 日涨幅", f"{metrics['change_60d_pct']:+.1f}%", "区间位置参考", "neutral"),
        _row("distance_yellow", "距黄线", f"{metrics['distance_yellow_pct']:+.1f}%", "黄线支撑参考", "positive" if above_yellow else "negative"),
        _row("distance_white", "距白线", f"{metrics['distance_white_pct']:+.1f}%", "白线短期参考", "positive" if close_now >= white_now else "negative"),
        _row("white", "白线", metrics["white_line"], "短期趋势线", "neutral"),
        _row("yellow", "黄线", metrics["yellow_line"], "中期趋势线", "neutral"),
        _row("low_60d", "60 日低点", metrics["low_60d"], "区间防守参考", "neutral"),
    ]

    return {
        "code": str(code),
        "quality_score": quality_score,
        "passed_dimensions": passed_dimensions,
        "status": status,
        "summary": summary,
        "metrics": metrics,
        "signal_quality": signal_quality,
        "position": position,
        "dimensions": dimensions,
    }
