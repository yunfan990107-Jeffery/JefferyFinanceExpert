"""Canonical Z Ge indicator and screener adapter for research responses."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
import logging
import math
from numbers import Integral, Real
from typing import Any

import numpy as np
import pandas as pd

from core.research_models import ZgSignal
from core.zg_indicators import (
    brick_signal,
    calc_brick,
    calc_kdj,
    calc_macd,
    deep_v_signal,
    oamv_status,
    trend_status,
    white_line,
    yellow_line,
)
from core.zg_screen import SCREENERS

logger = logging.getLogger(__name__)

ZG_VERSION = "zg-2026-08"
REQUIRED_COLUMNS = ("date", "open", "high", "low", "close", "volume")
_PREPARED_ATTR = "_zg_canonical_frame"
_AMOUNT_REASON_ATTR = "_zg_amount_unavailable_reason"
SCREENER_HORIZONS = {
    "B1": "short",
    "红砖": "short",
    "B1宽松": "short",
    "B2": "short",
    "单针": "short",
    "双上五": "short",
}


def run_screeners(
    code: str,
    df: pd.DataFrame | None = None,
) -> dict[str, dict[str, Any]]:
    """Run every registered screener without allowing one failure to escape."""
    results: dict[str, dict[str, Any]] = {}
    for name, screener in SCREENERS.items():
        try:
            result = screener(code, df)
            if not isinstance(result, dict):
                raise TypeError("screener result must be a dict")
            missing = {"hit", "score", "details"}.difference(result)
            if missing:
                raise ValueError(
                    f"screener result missing fields: {', '.join(sorted(missing))}"
                )
            normalized = _json_safe(dict(result))
            hit = normalized["hit"]
            if not isinstance(hit, bool):
                raise TypeError("screener hit must be boolean")
            score = normalized["score"]
            if isinstance(score, bool) or not isinstance(score, Real):
                raise TypeError("screener score must be numeric")
            if not math.isfinite(float(score)):
                raise ValueError("screener score must be finite")
            details = normalized["details"]
            if not isinstance(details, str) or not details.strip():
                raise TypeError("screener details must be a non-blank string")
            normalized["details"] = details.strip()
            results[name] = normalized
        except Exception as exc:  # each strategy is an independent failure boundary
            logger.exception("Z Ge screener %s failed for %s", name, code)
            results[name] = {
                "hit": False,
                "score": 0,
                "details": "计算失败",
                "error": "SCREENER_FAILED",
            }
    return results


def build_zg_bundle(
    code: str,
    df: pd.DataFrame,
    screener_results: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build aligned chart data, canonical signals, and legacy snapshots."""
    frame, amount_unavailable_reason = _validated_frame(df)
    times = frame["date"].dt.strftime("%Y-%m-%d").tolist()
    as_of = times[-1]
    close, high, low = frame["close"], frame["high"], frame["low"]

    white = _aligned_sequence(white_line(close), len(frame), "white_line")
    yellow = _aligned_sequence(yellow_line(close), len(frame), "yellow_line")
    brick_frame = calc_brick(high, low, close)
    brick_points = _brick_points(times, brick_frame)

    white_points = _line_points(times, white)
    yellow_points = _line_points(times, yellow)
    latest_yellow = _require_finite_float(yellow[-1], "latest yellow line")

    brick = _json_safe(brick_signal(high, low, close, latest_yellow))
    deep_v = _json_safe(deep_v_signal(high, low, close))
    if amount_unavailable_reason is None:
        oamv = _json_safe(oamv_status(frame["amount"], close))
    else:
        oamv = {"status": "UNAVAILABLE", "reason": amount_unavailable_reason}
    trend = _json_safe(trend_status(close))

    signals = [
        _signal(
            name="brick",
            hit=bool(brick.get("signal", False)),
            strength=_require_finite_float(brick.get("strength", 0.0), "brick strength"),
            horizon="short",
            values=brick,
            trigger_rule="砖型图绿转红且收盘位于黄线上方",
            invalidation_condition="砖型图红转绿或收盘跌破黄线",
            as_of=as_of,
        ),
        _signal(
            name="deep_v",
            hit=bool(deep_v.get("signals")),
            strength=float(len(deep_v.get("signals", []))),
            horizon="short",
            values=deep_v,
            trigger_rule="深V战法出现任一买入信号",
            invalidation_condition="深V买入信号消失或结构破坏",
            as_of=as_of,
        ),
        _signal(
            name="oamv",
            hit=oamv.get("status") == "HEALTHY",
            strength=_require_finite_float(oamv.get("cap", 0.0), "OAMV strength"),
            horizon="short",
            values=oamv,
            trigger_rule="0AMV状态为HEALTHY",
            invalidation_condition="0AMV状态不再为HEALTHY",
            as_of=as_of,
        ),
        _signal(
            name="trend",
            hit=bool(trend.get("daily_bull", False)),
            strength=1.0 if trend.get("daily_bull", False) else 0.0,
            horizon="medium",
            values=trend,
            trigger_rule="收盘位于黄线上方且白线位于黄线上方",
            invalidation_condition="收盘跌破黄线或白线跌破黄线",
            as_of=as_of,
        ),
    ]
    for name, result in (screener_results or {}).items():
        values = _json_safe(dict(result))
        signals.append(
            _signal(
                name=str(name),
                hit=bool(values.get("hit", False)),
                strength=_require_finite_float(
                    values.get("score", 0.0), f"{name} screener strength"
                ),
                horizon=SCREENER_HORIZONS.get(str(name), "short"),
                values=values,
                trigger_rule=f"{name}筛选条件全部或按阈值满足",
                invalidation_condition=f"{name}筛选条件不再满足",
                as_of=as_of,
            )
        )

    kdj = calc_kdj(high, low, close)
    macd = calc_macd(close)
    close_value = float(close.iloc[-1])
    dual_line = {
        "wl": _finite_or_none(white[-1], digits=2),
        "yl": _finite_or_none(yellow[-1], digits=2),
        "bull": bool(float(white[-1]) > float(yellow[-1])),
        "c_vs_yl": _rounded_ratio(close_value, latest_yellow),
        "c_vs_wl": _rounded_ratio(
            close_value, _require_finite_float(white[-1], "latest white line")
        ),
    }

    return {
        "code": str(code),
        "as_of": as_of,
        "chart": {
            "white_line": white_points,
            "yellow_line": yellow_points,
            "brick": brick_points,
        },
        "signals": signals,
        # Compatibility snapshots retained for the existing endpoint contract.
        "dual_line": dual_line,
        "kdj": {
            "k": _finite_or_none(kdj["K"].iloc[-1], digits=2),
            "d": _finite_or_none(kdj["D"].iloc[-1], digits=2),
            "j": _finite_or_none(kdj["J"].iloc[-1], digits=2),
        },
        "macd": {
            "dif": _finite_or_none(macd["DIF"].iloc[-1], digits=2),
            "dea": _finite_or_none(macd["DEA"].iloc[-1], digits=2),
            "bar": _finite_or_none(macd["MACD"].iloc[-1], digits=2),
        },
        "brick": brick,
        "deep_v": deep_v,
        "trend": trend.get("trend"),
        "trend_label": trend.get("trend_label"),
    }


def prepare_zg_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Validate and canonicalize one frame for every Z Ge consumer."""
    frame, _ = _validated_frame(df)
    return frame


def _validated_frame(df: pd.DataFrame) -> tuple[pd.DataFrame, str | None]:
    if isinstance(df, pd.DataFrame) and df.attrs.get(_PREPARED_ATTR) is True:
        return df, df.attrs.get(_AMOUNT_REASON_ATTR)
    if not isinstance(df, pd.DataFrame):
        raise ValueError("Z Ge market data must be a pandas DataFrame")
    if df.empty:
        raise ValueError("Z Ge market data must not be empty")
    if len(df) < 60:
        raise ValueError("Z Ge market data requires at least 60 rows")
    missing = [column for column in REQUIRED_COLUMNS if column not in df.columns]
    if missing:
        raise ValueError(f"Z Ge market data missing columns: {', '.join(missing)}")

    frame = df.loc[:, REQUIRED_COLUMNS].copy()
    allowed_date_types = (str, date, datetime, pd.Timestamp, np.datetime64)
    if not frame["date"].map(lambda value: isinstance(value, allowed_date_types)).all():
        raise ValueError("Z Ge market data contains invalid dates")
    try:
        parsed_dates = pd.to_datetime(frame["date"], errors="raise")
        if isinstance(parsed_dates.dtype, pd.DatetimeTZDtype):
            parsed_dates = parsed_dates.dt.tz_localize(None)
        frame["date"] = parsed_dates
    except (TypeError, ValueError) as exc:
        raise ValueError("Z Ge market data contains invalid dates") from exc
    if frame["date"].isna().any():
        raise ValueError("Z Ge market data contains invalid dates")

    for column in REQUIRED_COLUMNS[1:]:
        try:
            frame[column] = pd.to_numeric(frame[column], errors="raise").astype(float)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Z Ge market data column {column} must be numeric") from exc
        if not np.isfinite(frame[column].to_numpy()).all():
            raise ValueError(f"Z Ge market data column {column} must be finite")

    amount_unavailable_reason = "amount_missing"
    if "amount" in df.columns:
        try:
            amount = pd.to_numeric(df["amount"], errors="raise").astype(float)
        except (TypeError, ValueError):
            amount_unavailable_reason = "amount_invalid"
        else:
            if np.isfinite(amount.to_numpy()).all():
                frame["amount"] = amount
                amount_unavailable_reason = None
            else:
                amount_unavailable_reason = "amount_invalid"
    for column in ("pct_chg", "turnover"):
        if column not in df.columns:
            continue
        try:
            values = pd.to_numeric(df[column], errors="raise").astype(float)
        except (TypeError, ValueError):
            continue
        if np.isfinite(values.to_numpy()).all():
            frame[column] = values
    frame = frame.sort_values("date", kind="stable").reset_index(drop=True)
    frame.attrs[_PREPARED_ATTR] = True
    frame.attrs[_AMOUNT_REASON_ATTR] = amount_unavailable_reason
    return frame, amount_unavailable_reason


def _line_points(times: Sequence[str], values: Sequence[Any]) -> list[dict[str, Any]]:
    return [
        {"time": time, "value": _finite_or_none(value, digits=4)}
        for time, value in zip(times, values, strict=True)
    ]


def _brick_points(times: Sequence[str], frame: pd.DataFrame) -> list[dict[str, Any]]:
    required = (
        "brick_val",
        "is_red",
        "green_to_red",
        "red_to_green",
        "strength",
    )
    if not isinstance(frame, pd.DataFrame) or any(c not in frame.columns for c in required):
        raise ValueError("brick indicator returned an invalid shape")
    if len(frame) != len(times):
        raise ValueError("brick indicator length does not match market data")
    return [
        {
            "time": time,
            "value": _finite_or_none(row.brick_val, digits=4),
            "is_red": _bool_or_none(row.is_red),
            "green_to_red": _bool_or_none(row.green_to_red),
            "red_to_green": _bool_or_none(row.red_to_green),
            "strength": _finite_or_none(row.strength, digits=4),
        }
        for time, row in zip(times, frame.loc[:, required].itertuples(index=False), strict=True)
    ]


def _aligned_sequence(values: Any, expected: int, name: str) -> list[Any]:
    if isinstance(values, pd.Series):
        aligned = values.tolist()
    elif isinstance(values, np.ndarray):
        aligned = values.tolist()
    elif isinstance(values, Sequence) and not isinstance(values, (str, bytes)):
        aligned = list(values)
    else:
        raise ValueError(f"{name} indicator returned an invalid shape")
    if len(aligned) != expected:
        raise ValueError(f"{name} indicator length does not match market data")
    return aligned


def _signal(**payload: Any) -> dict[str, Any]:
    payload["version"] = ZG_VERSION
    signal = ZgSignal.model_validate(payload)
    return signal.model_dump(mode="json")


def _rounded_ratio(value: float, baseline: float) -> float | None:
    if baseline == 0:
        return None
    return round((value - baseline) / baseline * 100, 2)


def _bool_or_none(value: Any) -> bool | None:
    if pd.isna(value):
        return None
    return bool(value)


def _finite_or_none(value: Any, *, digits: int) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return round(number, digits)


def _require_finite_float(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be finite")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be finite") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    return number


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (Integral, np.integer)):
        return int(value)
    if isinstance(value, (Real, np.floating)):
        return _finite_or_none(value, digits=10)
    if isinstance(value, np.datetime64):
        return pd.Timestamp(value).isoformat().split("T", 1)[0]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (Sequence, pd.Series, np.ndarray)) and not isinstance(
        value, (str, bytes)
    ):
        return [_json_safe(item) for item in value]
    raise ValueError(f"unsupported non-JSON value: {type(value).__name__}")
