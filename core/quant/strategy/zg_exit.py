"""Z 哥卖出策略：硬止损、S1/S2、滴滴、放飞与砖型图分批退出。

本模块只负责根据日线与当前持仓产生退出动作，不负责下单和撮合。
所有经验阈值都可通过策略参数覆盖，便于后续回测寻优。
"""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Mapping

import pandas as pd

from core.quant.engine.portfolio import Position


SWING_EXIT_DEFAULTS: dict[str, Any] = {
    "hard_stop_enabled": True,
    "signal_stop_buffer_pct": 0.01,
    "yellow_break_days": 1,
    "didi_enabled": True,
    "s1_decline_pct": 3.0,
    "s1_volume_ratio": 1.5,
    "s1_big_lookback": 120,
    "s2_volume_ratio": 1.5,
    "s2_doji_body_pct": 1.0,
    "escape_profit_pct": 0.05,
    "escape_min_runup_pct": 0.02,
    "escape_max_days": 4,
    "flight_peak_drawdown_pct": 0.06,
    "flight_medium_gain_pct": 3.0,
    "dd_volume_ratio": 2.0,
    "bbi_break_days": 2,
}

BRICK_EXIT_DEFAULTS: dict[str, Any] = {
    **SWING_EXIT_DEFAULTS,
    "escape_max_days": 6,
    "brick_no_lift_days": 2,
}

STANDARD_EXIT_V2_DEFAULTS: dict[str, Any] = {
    "hard_stop_enabled": True,
    "signal_stop_buffer_pct": 0.0,
    "yellow_break_days": 1,
    "didi_enabled": True,
    "s1_decline_pct": 3.0,
    "s1_volume_ratio": 1.5,
    "s2_volume_ratio": 1.5,
    "s2_doji_body_pct": 1.0,
    "escape_profit_pct": 0.05,
    "escape_min_runup_pct": 0.03,
    "escape_max_days": 4,
    "flight_medium_gain_pct": 3.0,
    "bbi_break_days": 2,
}

BRICK_ULTRASHORT_V2_DEFAULTS: dict[str, Any] = {
    **STANDARD_EXIT_V2_DEFAULTS,
}

EXIT_3221_DEFAULTS: dict[str, Any] = {
    "hard_stop_enabled": True,
    "signal_stop_buffer_pct": 0.0,
    "yellow_break_days": 1,
    "didi_enabled": True,
    "s1_decline_pct": 3.0,
    "s1_volume_ratio": 1.5,
    "s1_doji_body_pct": 1.0,
    "s1_high_lookback": 20,
    "escape_min_runup_pct": 0.03,
    "escape_max_days": 4,
    "take_profit_returns": (0.20, 0.35, 0.51875),
    "take_profit_cumulative_sold": (0.30, 0.50, 0.70),
}

BRICK_3221_ULTRASHORT_DEFAULTS: dict[str, Any] = {
    **EXIT_3221_DEFAULTS,
}


@dataclass(frozen=True)
class ExitAction:
    """退出动作。

    ``fraction`` 是针对触发时剩余持仓的卖出比例，因此第二个
    1/2 动作可以在首次卖出 1/3 后精确保留初始仓位的 1/3。
    """

    reason: str
    fraction: float = 1.0


@dataclass
class _PositionState:
    entry_date: date
    entry_index: int = 0
    peak: float = 0.0
    bbi_profit_taken: bool = False
    dd_stages: int = 0
    brick_decline_taken: bool = False
    brick_reversal_taken: bool = False
    s1_seen: bool = False
    s1_reduced: bool = False
    white_break_taken: bool = False
    had_profit: bool = False
    flight_half_taken: bool = False
    stood_above_white: bool = False
    take_profit_stage: int = 0


def bbi_line(close: pd.Series) -> pd.Series:
    """标准 BBI：MA3、MA6、MA12、MA24 的算术平均。"""
    values = [close.astype(float).rolling(n, min_periods=1).mean() for n in (3, 6, 12, 24)]
    return sum(values) / len(values)


def white_line(close: pd.Series) -> pd.Series:
    """白线：EMA(EMA(C, 10), 10)，与现有 Z 哥指标保持一致。"""
    first = close.astype(float).ewm(span=10, adjust=False).mean()
    return first.ewm(span=10, adjust=False).mean()


def yellow_line(close: pd.Series) -> pd.Series:
    """黄线：(MA14 + MA28 + MA57 + MA114) / 4。"""
    close = close.astype(float)
    return sum(close.rolling(n, min_periods=1).mean() for n in (14, 28, 57, 114)) / 4


def is_didi_stop(frame: pd.DataFrame, index: int) -> bool:
    """滴滴止损：连续两根阴线，第二根收盘跌破第一根最低价。"""
    if index < 1:
        return False
    previous = frame.iloc[index - 1]
    current = frame.iloc[index]
    previous_bearish = float(previous["continuous_close"]) < float(previous["continuous_open"])
    current_bearish = float(current["continuous_close"]) < float(current["continuous_open"])
    return bool(
        previous_bearish
        and current_bearish
        and float(current["continuous_close"]) < float(previous["continuous_low"])
    )


def is_s1(
    frame: pd.DataFrame,
    index: int,
    white: pd.Series,
    *,
    decline_pct: float = 3.0,
    volume_ratio: float = 1.5,
    require_white_break: bool = True,
) -> bool:
    """S1 确认：大阴线、放量且收盘跌破白线，三项缺一不可。"""
    if index < 5:
        return False
    row = frame.iloc[index]
    pre_close = float(row["pre_close"])
    decline = (float(row["close"]) / pre_close - 1.0) * 100.0
    volume = float(row["volume_shares"])
    prior_average = float(frame["volume_shares"].iloc[index - 5 : index].mean())
    return bool(
        decline <= -abs(decline_pct)
        and float(row["close"]) < float(row["open"])
        and prior_average > 0
        and volume > prior_average * volume_ratio
        and (
            not require_white_break
            or float(row["continuous_close"]) < float(white.iloc[index])
        )
    )


def is_volume_bearish_s1(
    frame: pd.DataFrame,
    index: int,
    *,
    decline_pct: float = 3.0,
    volume_ratio: float = 1.5,
) -> bool:
    """新 S1：跌幅、阴线和此前五日均量同时满足，边界计入。"""
    if index < 5:
        return False
    row = frame.iloc[index]
    pre_close = float(row["pre_close"])
    prior_average = float(frame["volume_shares"].iloc[index - 5 : index].mean())
    decline = (pre_close - float(row["close"])) / max(pre_close, 1e-9) * 100.0
    return bool(
        decline + 1e-9 >= abs(decline_pct)
        and float(row["close"]) < float(row["open"])
        and prior_average > 0
        and float(row["volume_shares"]) + 1e-9
        >= prior_average * volume_ratio
    )


def is_high_volume_doji(
    frame: pd.DataFrame,
    index: int,
    *,
    lookback: int = 20,
    body_pct: float = 1.0,
    volume_ratio: float = 1.5,
) -> bool:
    """新 S1：近二十日最高位的放量十字星。"""
    if index < max(lookback - 1, 5):
        return False
    row = frame.iloc[index]
    open_price = float(row["open"])
    if open_price <= 0:
        return False
    prior_average = float(frame["volume_shares"].iloc[index - 5 : index].mean())
    rolling_high = float(
        frame["high"].iloc[index - lookback + 1 : index + 1].max()
    )
    candle_body_pct = abs(float(row["close"]) / open_price - 1.0) * 100.0
    return bool(
        float(row["high"]) + 1e-9 >= rolling_high
        and candle_body_pct <= body_pct + 1e-9
        and prior_average > 0
        and float(row["volume_shares"]) + 1e-9
        >= prior_average * volume_ratio
    )


def prepare_zg_exit_frames(bars: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Precompute immutable per-security series shared by strategy runs."""
    frames: dict[str, pd.DataFrame] = {}
    required = [
        "trade_date",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "volume_shares",
        "continuous_open",
        "continuous_high",
        "continuous_low",
        "continuous_close",
        "is_st_approx",
        "up_limit",
    ]
    for code, raw in bars.groupby("ts_code", sort=False):
        frame = raw.sort_values("trade_date")[required].reset_index(drop=True).copy()
        close = frame["continuous_close"].astype(float)
        frame["__white"] = white_line(close)
        frame["__yellow"] = yellow_line(close)
        frame["__bbi"] = bbi_line(close)
        frame["__return_pct"] = close.pct_change(fill_method=None) * 100.0
        volume = frame["volume_shares"].astype(float)
        frame["__prior_volume_5"] = volume.shift(1).rolling(5).mean()
        frame["__rolling_high_20"] = frame["high"].astype(float).rolling(20).max()
        yellow_below = close < frame["__yellow"]
        frame["__yellow_below_streak"] = (
            yellow_below.groupby((~yellow_below).cumsum()).cumsum().astype("int32")
        )
        previous_bearish = (
            frame["continuous_close"].shift(1)
            < frame["continuous_open"].shift(1)
        )
        current_bearish = frame["continuous_close"] < frame["continuous_open"]
        frame["__didi_stop"] = (
            previous_bearish
            & current_bearish
            & (frame["continuous_close"] < frame["continuous_low"].shift(1))
        )
        frames[code] = frame
    return frames


def prepare_brick_signals(signal_frame: pd.DataFrame) -> pd.DataFrame:
    """Build the shared brick lookup used by every ultrashort profile."""
    return ZGExitRules._build_brick_signals(signal_frame)


class ZGExitRules:
    """Z 哥分层退出状态机。"""

    def __init__(
        self,
        profile: str,
        signal_frame: pd.DataFrame,
        bars: pd.DataFrame,
        params: Mapping[str, Any] | None = None,
        prepared_frames: Mapping[str, pd.DataFrame] | None = None,
        prepared_brick_signals: pd.DataFrame | None = None,
        economic_close_field: str = "close",
        entry_fill_at: str = "next_open",
        entry_signal_dates: set[tuple[str, date]] | None = None,
    ) -> None:
        known_profiles = {
            "zg_swing_v1",
            "zg_brick_v1",
            "zg_standard_v2",
            "zg_brick_ultrashort_v2",
            "zg_3221_v1",
            "zg_brick_3221_ultrashort_v1",
        }
        if profile not in known_profiles:
            raise ValueError(f"unsupported ZG exit profile: {profile}")
        self.profile = profile
        self._economic_close_field = economic_close_field
        self._economic_low_field = (
            "continuous_low"
            if economic_close_field == "continuous_close"
            else "low"
        )
        defaults = {
            "zg_swing_v1": SWING_EXIT_DEFAULTS,
            "zg_brick_v1": BRICK_EXIT_DEFAULTS,
            "zg_standard_v2": STANDARD_EXIT_V2_DEFAULTS,
            "zg_brick_ultrashort_v2": BRICK_ULTRASHORT_V2_DEFAULTS,
            "zg_3221_v1": EXIT_3221_DEFAULTS,
            "zg_brick_3221_ultrashort_v1": BRICK_3221_ULTRASHORT_DEFAULTS,
        }
        self.params = dict(defaults[profile])
        if params:
            self.params.update(params)
        self._entry_fill_at = entry_fill_at
        self._entry_signal_dates = entry_signal_dates or set()
        self._frames = (
            dict(prepared_frames)
            if prepared_frames is not None
            else prepare_zg_exit_frames(bars)
        )
        self._dates_by_code = {
            code: frame["trade_date"].tolist()
            for code, frame in self._frames.items()
        }
        self._position_state: dict[str, _PositionState] = {}
        self._brick_signals = (
            (
                prepared_brick_signals
                if prepared_brick_signals is not None
                else self._build_brick_signals(signal_frame)
            )
            if profile
            in {
                "zg_brick_v1",
                "zg_brick_ultrashort_v2",
                "zg_brick_3221_ultrashort_v1",
            }
            else pd.DataFrame()
        )

    @staticmethod
    def _build_brick_signals(signal_frame: pd.DataFrame) -> pd.DataFrame:
        columns = [
            column
            for column in signal_frame.columns
            if column.endswith((".brick_value", ".is_red", ".red_to_green"))
        ]
        if signal_frame.empty or not columns:
            return pd.DataFrame()
        return signal_frame.set_index(["ts_code", "trade_date"])[columns]

    def should_exit(
        self,
        ts_code: str,
        trade_date: date,
        position: Position,
        bar: pd.Series,
    ) -> ExitAction | None:
        frame = self._frames.get(ts_code)
        if frame is None or frame.empty or position.last_buy_date is None:
            return None
        index = self._index_for(ts_code, trade_date)
        if index is None:
            return None
        entry_index = self._index_for(ts_code, position.last_buy_date)
        if entry_index is None:
            entry_index = 0
        state = self._state_for(
            ts_code,
            position,
            float(bar[self._economic_close_field]),
            entry_index,
        )
        close = float(bar[self._economic_close_field])
        state.peak = max(state.peak, close)

        if self.profile in {"zg_3221_v1", "zg_brick_3221_ultrashort_v1"}:
            action = self._full_exit_3221(
                ts_code, frame, index, position, state
            )
            if action is not None:
                return action
            if self.profile == "zg_brick_3221_ultrashort_v1":
                action = self._brick_ultrashort_v2(
                    ts_code, trade_date, frame, index, position
                )
                if action is not None:
                    return action
            return self._take_profit_3221(frame, index, position, state)

        if self.profile in {"zg_standard_v2", "zg_brick_ultrashort_v2"}:
            action = self._hard_risk_v2(frame, index, position, state)
            if action is not None:
                return action
            if self.profile == "zg_brick_ultrashort_v2":
                return self._brick_ultrashort_v2(
                    ts_code, trade_date, frame, index, position
                )
            action = self._s_signals_v2(frame, index, state)
            if action is not None:
                return action
            return self._flight_exit_v2(frame, index, position, state)

        action = self._hard_risk(frame, index, position, state)
        if action is not None:
            return action
        action = self._s_signals(frame, index, state)
        if action is not None:
            return action
        if self.profile == "zg_brick_v1":
            action = self._brick_exit(ts_code, trade_date, frame, index, position, state)
            if action is not None:
                return action
        return self._flight_exit(frame, index, position, state)

    def _full_exit_3221(
        self,
        ts_code: str,
        frame: pd.DataFrame,
        index: int,
        position: Position,
        state: _PositionState,
    ) -> ExitAction | None:
        close = float(frame.at[index, self._economic_close_field])
        if bool(frame.at[index, "is_st_approx"]):
            return ExitAction("st_approx")

        entry_index = state.entry_index
        if bool(self.params["hard_stop_enabled"]):
            signal_index = self._entry_signal_index(ts_code, frame, entry_index)
            signal_low = float(frame.at[signal_index, self._economic_low_field])
            stop_price = signal_low * (
                1.0 - float(self.params["signal_stop_buffer_pct"])
            )
            if close < stop_price:
                return ExitAction("signal_candle_stop")

        if int(frame.at[index, "__yellow_below_streak"]) >= int(
            self.params["yellow_break_days"]
        ):
            return ExitAction("yellow_line_break")

        if self._crosses_below_white(frame, index, entry_index, state):
            return ExitAction("white_line_break")

        average_cost = float(position.average_cost)
        if average_cost > 0:
            state.had_profit = state.had_profit or state.peak > average_cost
            if state.had_profit and close <= average_cost:
                return ExitAction("profit_back_to_cost")

        if bool(self.params["didi_enabled"]) and bool(
            frame.at[index, "__didi_stop"]
        ):
            return ExitAction("didi_stop")

        if self._is_volume_bearish_s1_fast(
            frame, index,
            decline_pct=float(self.params["s1_decline_pct"]),
            volume_ratio=float(self.params["s1_volume_ratio"]),
        ):
            return ExitAction("s1_volume_bearish")
        if self._is_high_volume_doji_fast(
            frame, index,
            lookback=int(self.params["s1_high_lookback"]),
            body_pct=float(self.params["s1_doji_body_pct"]),
            volume_ratio=float(self.params["s1_volume_ratio"]),
        ):
            return ExitAction("s1_high_volume_doji")

        holding_days = index - entry_index + 1
        runup = state.peak / max(average_cost, 1e-9) - 1.0
        if (
            holding_days >= int(self.params["escape_max_days"])
            and runup < float(self.params["escape_min_runup_pct"])
        ):
            return ExitAction("failed_to_escape_cost")
        return None

    def _entry_signal_index(
        self, ts_code: str, frame: pd.DataFrame, entry_index: int
    ) -> int:
        if self._entry_fill_at == "same_close":
            return entry_index
        if self._entry_fill_at == "same_close_with_limit_fallback":
            previous_index = max(entry_index - 1, 0)
            previous_date = frame.at[previous_index, "trade_date"]
            previous_key = (ts_code, previous_date)
            previous_was_limit_signal = bool(
                previous_key in self._entry_signal_dates
                and float(frame.at[previous_index, "close"])
                >= float(frame.at[previous_index, "up_limit"]) * (1.0 - 1e-9)
            )
            return previous_index if previous_was_limit_signal else entry_index
        return max(entry_index - 1, 0)

    def _crosses_below_white(
        self,
        frame: pd.DataFrame,
        index: int,
        entry_index: int,
        state: _PositionState,
    ) -> bool:
        current_close = float(frame.at[index, self._economic_close_field])
        current_white = float(frame.at[index, "__white"])
        if index > entry_index:
            previous_close = float(frame.at[index - 1, self._economic_close_field])
            previous_white = float(frame.at[index - 1, "__white"])
            if previous_close >= previous_white:
                state.stood_above_white = True
            if (
                state.stood_above_white
                and previous_close >= previous_white
                and current_close < current_white
            ):
                return True
        if current_close >= current_white:
            state.stood_above_white = True
        return False

    def _take_profit_3221(
        self,
        frame: pd.DataFrame,
        index: int,
        position: Position,
        state: _PositionState,
    ) -> ExitAction | None:
        average_cost = float(position.average_cost)
        if average_cost <= 0:
            return None
        close = float(frame.at[index, self._economic_close_field])
        gain = close / average_cost - 1.0
        targets = tuple(float(value) for value in self.params["take_profit_returns"])
        cumulative = (0.0,) + tuple(
            float(value) for value in self.params["take_profit_cumulative_sold"]
        )
        target_stage = state.take_profit_stage
        for stage, target in enumerate(targets, 1):
            if gain + 1e-9 >= target:
                target_stage = stage
        if target_stage <= state.take_profit_stage:
            return None

        previous_sold = cumulative[state.take_profit_stage]
        target_sold = cumulative[target_stage]
        fraction = (target_sold - previous_sold) / (1.0 - previous_sold)
        state.take_profit_stage = target_stage
        return ExitAction(f"take_profit_3221_stage_{target_stage}", fraction)

    def _index_for(self, ts_code: str, trade_date: date) -> int | None:
        dates = self._dates_by_code.get(ts_code)
        if not dates:
            return None
        index = bisect_left(dates, trade_date)
        if index >= len(dates) or dates[index] != trade_date:
            return None
        return index

    @staticmethod
    def _is_volume_bearish_s1_fast(
        frame: pd.DataFrame,
        index: int,
        *,
        decline_pct: float,
        volume_ratio: float,
    ) -> bool:
        if index < 5:
            return False
        pre_close = float(frame.at[index, "pre_close"])
        prior_average = float(frame.at[index, "__prior_volume_5"])
        close = float(frame.at[index, "close"])
        decline = (pre_close - close) / max(pre_close, 1e-9) * 100.0
        return bool(
            decline + 1e-9 >= abs(decline_pct)
            and close < float(frame.at[index, "open"])
            and prior_average > 0
            and float(frame.at[index, "volume_shares"]) + 1e-9
            >= prior_average * volume_ratio
        )

    @staticmethod
    def _is_high_volume_doji_fast(
        frame: pd.DataFrame,
        index: int,
        *,
        lookback: int,
        body_pct: float,
        volume_ratio: float,
    ) -> bool:
        if index < max(lookback - 1, 5):
            return False
        if lookback != 20:
            return is_high_volume_doji(
                frame,
                index,
                lookback=lookback,
                body_pct=body_pct,
                volume_ratio=volume_ratio,
            )
        open_price = float(frame.at[index, "open"])
        if open_price <= 0:
            return False
        close = float(frame.at[index, "close"])
        prior_average = float(frame.at[index, "__prior_volume_5"])
        rolling_high = float(frame.at[index, "__rolling_high_20"])
        candle_body_pct = abs(close / open_price - 1.0) * 100.0
        return bool(
            float(frame.at[index, "high"]) + 1e-9 >= rolling_high
            and candle_body_pct <= body_pct + 1e-9
            and prior_average > 0
            and float(frame.at[index, "volume_shares"]) + 1e-9
            >= prior_average * volume_ratio
        )

    def _hard_risk_v2(
        self,
        frame: pd.DataFrame,
        index: int,
        position: Position,
        state: _PositionState,
    ) -> ExitAction | None:
        row = frame.iloc[index]
        close = float(row[self._economic_close_field])
        if bool(row.get("is_st_approx", False)):
            return ExitAction("st_approx")

        entry_index = self._date_index(frame, position.last_buy_date)
        if bool(self.params["hard_stop_enabled"]):
            signal_low = float(
                frame.iloc[entry_index][self._economic_low_field]
            )
            stop_price = signal_low * (
                1.0 - float(self.params["signal_stop_buffer_pct"])
            )
            if close < stop_price:
                return ExitAction("signal_candle_stop")

        if self._consecutive_below(
            frame, index, "__yellow"
        ) >= int(self.params["yellow_break_days"]):
            return ExitAction("yellow_line_break")

        average_cost = float(position.average_cost)
        if average_cost > 0:
            state.had_profit = state.had_profit or state.peak > average_cost
            if state.had_profit and close <= average_cost:
                return ExitAction("profit_back_to_cost")

        if bool(self.params["didi_enabled"]) and is_didi_stop(frame, index):
            return ExitAction("didi_stop")

        holding_days = index - entry_index + 1
        runup = state.peak / max(average_cost, 1e-9) - 1.0
        if (
            holding_days >= int(self.params["escape_max_days"])
            and runup < float(self.params["escape_min_runup_pct"])
        ):
            return ExitAction("failed_to_escape_cost")
        return None

    def _s_signals_v2(
        self, frame: pd.DataFrame, index: int, state: _PositionState
    ) -> ExitAction | None:
        if is_s1(
            frame,
            index,
            frame["__white"],
            decline_pct=float(self.params["s1_decline_pct"]),
            volume_ratio=float(self.params["s1_volume_ratio"]),
            require_white_break=False,
        ):
            state.s1_seen = True
            if not state.s1_reduced:
                state.s1_reduced = True
                return ExitAction("s1_take_half", 0.5)
        if state.s1_seen and self._is_s2(frame, index):
            return ExitAction("s2_rebound_exhaustion")
        return None

    def _flight_exit_v2(
        self,
        frame: pd.DataFrame,
        index: int,
        position: Position,
        state: _PositionState,
    ) -> ExitAction | None:
        average_cost = float(position.average_cost)
        if (
            average_cost <= 0
            or state.peak
            < average_cost * (1.0 + float(self.params["escape_profit_pct"]))
        ):
            return None
        if not state.flight_half_taken and self._two_large_bullish(frame, index):
            state.flight_half_taken = True
            return ExitAction("flight_take_half", 0.5)
        if state.flight_half_taken and self._consecutive_below(
            frame, index, "__bbi"
        ) >= int(self.params["bbi_break_days"]):
            return ExitAction("bbi_break_confirmed")
        return None

    def _brick_ultrashort_v2(
        self,
        ts_code: str,
        trade_date: date,
        frame: pd.DataFrame,
        index: int,
        position: Position,
    ) -> ExitAction | None:
        if index <= self._date_index(frame, position.last_buy_date):
            return None
        signal = self._signal_at(ts_code, trade_date)
        prefix = self._brick_prefix(signal)
        if prefix and not bool(signal.get(f"{prefix}.is_red", True)):
            return ExitAction("brick_turns_green")
        if prefix and bool(signal.get(f"{prefix}.red_to_green", False)):
            return ExitAction("brick_turns_green")
        return None

    def _state_for(
        self,
        ts_code: str,
        position: Position,
        close: float,
        entry_index: int,
    ) -> _PositionState:
        state = self._position_state.get(ts_code)
        if state is None or state.entry_date != position.last_buy_date:
            state = _PositionState(
                entry_date=position.last_buy_date,
                entry_index=entry_index,
                peak=close,
            )
            self._position_state[ts_code] = state
        return state

    def _hard_risk(
        self,
        frame: pd.DataFrame,
        index: int,
        position: Position,
        state: _PositionState,
    ) -> ExitAction | None:
        row = frame.iloc[index]
        close = float(row[self._economic_close_field])
        if bool(row.get("is_st_approx", False)):
            return ExitAction("st_approx")

        if bool(self.params["hard_stop_enabled"]):
            entry_index = self._date_index(frame, position.last_buy_date)
            signal_index = max(entry_index - 1, 0)
            signal_low = float(
                frame.iloc[signal_index][self._economic_low_field]
            )
            stop_price = signal_low * (1.0 - float(self.params["signal_stop_buffer_pct"]))
            if close <= stop_price:
                return ExitAction("signal_candle_stop")

        if self._consecutive_below(frame, index, "__yellow") >= int(self.params["yellow_break_days"]):
            return ExitAction("yellow_line_break")

        average_cost = float(position.average_cost)
        if average_cost > 0:
            runup = state.peak / average_cost - 1.0
            if runup >= float(self.params["escape_profit_pct"]) and close <= average_cost:
                return ExitAction("profit_back_to_cost")

        if bool(self.params["didi_enabled"]) and is_didi_stop(frame, index):
            return ExitAction("didi_stop")

        holding_days = index - self._date_index(frame, position.last_buy_date) + 1
        max_days = int(self.params["escape_max_days"])
        runup = state.peak / max(float(position.average_cost), 1e-9) - 1.0
        if holding_days >= max_days and runup < float(self.params["escape_min_runup_pct"]):
            return ExitAction("failed_to_escape_cost")
        return None

    def _s_signals(self, frame: pd.DataFrame, index: int, state: _PositionState) -> ExitAction | None:
        if is_s1(
            frame,
            index,
            frame["__white"],
            decline_pct=float(self.params["s1_decline_pct"]),
            volume_ratio=float(self.params["s1_volume_ratio"]),
        ):
            state.s1_seen = True
            start = max(index - int(self.params["s1_big_lookback"]), 0)
            history = frame["volume_shares"].iloc[start:index]
            is_big = not history.empty and float(frame.iloc[index]["volume_shares"]) >= float(history.max())
            if is_big:
                return ExitAction("s1_big")
            if not state.s1_reduced:
                state.s1_reduced = True
                return ExitAction("s1_small", 0.5)

        if state.s1_seen and self._is_s2(frame, index):
            return ExitAction("s2_rebound_exhaustion")
        return None

    def _is_s2(self, frame: pd.DataFrame, index: int) -> bool:
        if index < 5:
            return False
        row = frame.iloc[index]
        body_pct = abs(float(row["continuous_close"]) / float(row["continuous_open"]) - 1.0) * 100.0
        prior_average = float(frame["volume_shares"].iloc[index - 5 : index].mean())
        return bool(
            float(row["continuous_close"]) > float(frame.iloc[index - 1]["continuous_close"])
            and body_pct <= float(self.params["s2_doji_body_pct"])
            and prior_average > 0
            and float(row["volume_shares"]) >= prior_average * float(self.params["s2_volume_ratio"])
        )

    def _brick_exit(
        self,
        ts_code: str,
        trade_date: date,
        frame: pd.DataFrame,
        index: int,
        position: Position,
        state: _PositionState,
    ) -> ExitAction | None:
        signal = self._signal_at(ts_code, trade_date)
        prefix = self._brick_prefix(signal)
        reversal = bool(signal.get(f"{prefix}.red_to_green", False)) if prefix else False
        value = signal.get(f"{prefix}.brick_value") if prefix else None
        previous_signal = self._previous_signal(ts_code, frame, index)
        previous_value = previous_signal.get(f"{prefix}.brick_value") if prefix else None

        if reversal and not state.brick_reversal_taken:
            state.brick_reversal_taken = True
            return ExitAction("brick_red_to_green", 0.5)
        if (
            value is not None
            and previous_value is not None
            and not pd.isna(value)
            and not pd.isna(previous_value)
            and float(value) < float(previous_value)
            and not state.brick_decline_taken
        ):
            state.brick_decline_taken = True
            return ExitAction("brick_value_decline", 1.0 / 3.0)

        holding_days = index - self._date_index(frame, position.last_buy_date) + 1
        runup = state.peak / max(float(position.average_cost), 1e-9) - 1.0
        if (
            holding_days >= int(self.params["brick_no_lift_days"])
            and runup < float(self.params["escape_min_runup_pct"])
        ):
            return ExitAction("brick_no_lift")
        if holding_days >= int(self.params["escape_max_days"]):
            return ExitAction("brick_max_holding")
        return None

    def _flight_exit(
        self,
        frame: pd.DataFrame,
        index: int,
        position: Position,
        state: _PositionState,
    ) -> ExitAction | None:
        close = float(frame.iloc[index][self._economic_close_field])
        average_cost = float(position.average_cost)
        if average_cost <= 0 or state.peak < average_cost * (1.0 + float(self.params["escape_profit_pct"])):
            return None

        if close <= state.peak * (1.0 - float(self.params["flight_peak_drawdown_pct"])):
            return ExitAction("flight_peak_drawdown")

        if self._is_dd_volume_candle(frame, index) and state.dd_stages < 2:
            state.dd_stages += 1
            return ExitAction(f"dd_volume_stage_{state.dd_stages}", 1.0 / 3.0 if state.dd_stages == 1 else 0.5)

        if not state.bbi_profit_taken and self._two_bullish_above_bbi(frame, index):
            state.bbi_profit_taken = True
            return ExitAction("bbi_two_bullish_take_half", 0.5)

        if self._consecutive_below(frame, index, "__bbi") >= int(self.params["bbi_break_days"]):
            return ExitAction("bbi_break_confirmed")
        if close < float(frame.iloc[index]["__white"]) and not state.white_break_taken:
            state.white_break_taken = True
            return ExitAction("white_line_break", 0.5)
        return None

    def _is_dd_volume_candle(self, frame: pd.DataFrame, index: int) -> bool:
        if index < 1:
            return False
        row = frame.iloc[index]
        previous = frame.iloc[index - 1]
        return bool(
            float(row["continuous_close"]) > float(row["continuous_open"])
            and float(previous["continuous_close"]) < float(previous["continuous_open"])
            and float(row["volume_shares"]) >= float(previous["volume_shares"]) * float(self.params["dd_volume_ratio"])
        )

    def _two_bullish_above_bbi(self, frame: pd.DataFrame, index: int) -> bool:
        if index < 1:
            return False
        threshold = float(self.params["flight_medium_gain_pct"])
        for offset in (index - 1, index):
            row = frame.iloc[offset]
            if not (
                float(row["continuous_close"]) > float(row["continuous_open"])
                and float(row["__return_pct"]) >= threshold
                and float(row["continuous_close"]) > float(row["__bbi"])
            ):
                return False
        return True

    def _two_large_bullish(self, frame: pd.DataFrame, index: int) -> bool:
        if index < 1:
            return False
        threshold = float(self.params["flight_medium_gain_pct"])
        return all(
            float(frame.iloc[offset]["continuous_close"])
            > float(frame.iloc[offset]["continuous_open"])
            and float(frame.iloc[offset]["__return_pct"]) >= threshold
            for offset in (index - 1, index)
        )

    @staticmethod
    def _date_index(frame: pd.DataFrame, trade_date: date) -> int:
        matches = frame.index[frame["trade_date"] == trade_date]
        return int(matches[-1]) if len(matches) else 0

    @staticmethod
    def _consecutive_below(frame: pd.DataFrame, index: int, line: str) -> int:
        count = 0
        for offset in range(index, -1, -1):
            if float(frame.iloc[offset]["continuous_close"]) < float(frame.iloc[offset][line]):
                count += 1
            else:
                break
        return count

    @staticmethod
    def _brick_prefix(signal: Mapping[str, Any]) -> str | None:
        for key in signal:
            for suffix in (".brick_value", ".is_red", ".red_to_green"):
                if key.endswith(suffix):
                    return key[: -len(suffix)]
        return None

    def _previous_signal(self, ts_code: str, frame: pd.DataFrame, index: int) -> Mapping[str, Any]:
        if index < 1:
            return {}
        return self._signal_at(ts_code, frame.iloc[index - 1]["trade_date"])

    def _signal_at(self, ts_code: str, trade_date: date) -> Mapping[str, Any]:
        if self._brick_signals.empty:
            return {}
        try:
            row = self._brick_signals.loc[(ts_code, trade_date)]
        except KeyError:
            return {}
        return row.to_dict()
