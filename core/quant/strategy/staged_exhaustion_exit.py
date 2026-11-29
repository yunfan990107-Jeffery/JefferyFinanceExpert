"""D24 量价与动量衰竭分批退出规则。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum

import numpy as np
import pandas as pd

from core.quant.engine.portfolio import Position
from core.quant.strategy.zg_exit import ExitAction


@dataclass(frozen=True)
class StagedExitParams:
    """D24 预注册参数。"""

    activation_runup: float = 0.08
    pivot_radius: int = 2
    prior_pivot_max_gap: int = 20
    volume_ratio: float = 1.5
    price_high_lookback: int = 20
    volume_lookback: int = 5
    max_stall_return_pct: float = 1.0
    max_close_location: float = 0.5
    max_holding_days: int = 20
    stop_loss_pct: float = 0.07


DEFAULT_STAGED_EXIT_PARAMS = StagedExitParams()


class ExitVariant(StrEnum):
    """D24 冻结退出候选。"""

    BASELINE = "d23_baseline"
    VOLUME = "volume_exhaustion_staged"
    MACD = "macd_divergence_staged"
    UNION = "union_staged"


@dataclass
class _StagedPositionState:
    entry_date: date
    initial_shares: int
    peak_close: float
    stage1_filled: bool = False
    stage2_filled: bool = False
    pending_stage: int | None = None
    shares_before_pending: int | None = None
    stage1_signal_date: date | None = None


def confirmed_macd_top_divergence(
    high: pd.Series,
    dif: pd.Series,
    *,
    radius: int = 2,
    max_gap: int = 20,
) -> pd.Series:
    """在右侧 ``radius`` 根 K 线结束后确认 DIF 顶背离。"""

    if len(high) != len(dif):
        raise ValueError("high and dif must have equal length")
    if radius <= 0:
        raise ValueError("radius must be positive")
    if max_gap < radius * 2 - 1:
        raise ValueError("max_gap is too short for confirmed pivots")

    high_values = pd.to_numeric(high, errors="coerce").to_numpy(dtype=float)
    dif_values = pd.to_numeric(dif, errors="coerce").to_numpy(dtype=float)
    result = np.zeros(len(high_values), dtype=bool)
    pivots: list[int] = []

    for center in range(radius, len(high_values) - radius):
        value = high_values[center]
        momentum = dif_values[center]
        window = high_values[center - radius : center + radius + 1]
        if not np.isfinite(value) or not np.isfinite(momentum):
            continue
        if not np.isfinite(window).all():
            continue
        if value != float(np.max(window)) or int(np.count_nonzero(window == value)) != 1:
            continue

        previous = next(
            (
                index
                for index in reversed(pivots)
                if 3 <= center - index <= max_gap
            ),
            None,
        )
        if previous is not None:
            if value > high_values[previous] and momentum < dif_values[previous]:
                result[center + radius] = True
        pivots.append(center)

    return pd.Series(result, index=high.index, dtype=bool)


def _prepare_one_stock(
    frame: pd.DataFrame,
    params: StagedExitParams,
) -> pd.DataFrame:
    result = frame.copy()
    close = pd.to_numeric(result["continuous_close"], errors="coerce")
    high = pd.to_numeric(result["continuous_high"], errors="coerce")
    low = pd.to_numeric(result["continuous_low"], errors="coerce")
    volume = pd.to_numeric(result["volume_shares"], errors="coerce")

    result["__ma5"] = close.rolling(5, min_periods=5).mean()
    ema12 = close.ewm(span=12, adjust=False, min_periods=60).mean()
    ema26 = close.ewm(span=26, adjust=False, min_periods=60).mean()
    result["__dif"] = ema12 - ema26
    result["__dea"] = result["__dif"].ewm(span=9, adjust=False, min_periods=1).mean()
    result["__macd_hist"] = 2.0 * (result["__dif"] - result["__dea"])
    result["__confirmed_macd_top_divergence"] = confirmed_macd_top_divergence(
        high,
        result["__dif"],
        radius=params.pivot_radius,
        max_gap=params.prior_pivot_max_gap,
    )

    result["__prior_high20"] = high.shift(1).rolling(
        params.price_high_lookback,
        min_periods=params.price_high_lookback,
    ).max()
    result["__prior_volume5"] = volume.shift(1).rolling(
        params.volume_lookback,
        min_periods=params.volume_lookback,
    ).mean()
    result["__daily_return_pct"] = close.pct_change() * 100.0
    spread = high - low
    result["__close_location"] = (close - low).div(spread.where(spread.gt(0)))
    result["__volume_price_exhaustion"] = (
        high.ge(result["__prior_high20"])
        & volume.ge(result["__prior_volume5"] * params.volume_ratio)
        & result["__daily_return_pct"].le(params.max_stall_return_pct)
        & result["__close_location"].le(params.max_close_location)
        & spread.gt(0)
    ).fillna(False)
    return result


def prepare_staged_exit_frame(
    bars: pd.DataFrame,
    params: StagedExitParams = DEFAULT_STAGED_EXIT_PARAMS,
) -> pd.DataFrame:
    """为 D24 状态机预计算逐股票点时指标。"""

    required = {
        "ts_code",
        "trade_date",
        "continuous_high",
        "continuous_low",
        "continuous_close",
        "volume_shares",
    }
    missing = required.difference(bars.columns)
    if missing:
        raise ValueError(f"missing staged exit columns: {sorted(missing)}")
    if bars.empty:
        return bars.copy()

    ordered = bars.sort_values(["ts_code", "trade_date"], kind="mergesort")
    frames = [
        _prepare_one_stock(frame, params)
        for _, frame in ordered.groupby("ts_code", sort=False)
    ]
    return pd.concat(frames).sort_index()


class StagedExhaustionExitRules:
    """7%硬止损、20日上限和成交感知的两档利润保护。"""

    def __init__(
        self,
        variant: ExitVariant | str,
        prepared_frame: pd.DataFrame,
        *,
        params: StagedExitParams = DEFAULT_STAGED_EXIT_PARAMS,
    ) -> None:
        self.variant = ExitVariant(variant)
        self.params = params
        self._frames = {
            str(code): frame.sort_values("trade_date").reset_index(drop=True)
            for code, frame in prepared_frame.groupby("ts_code", sort=False)
        }
        self._date_indices = {
            code: {
                value: index
                for index, value in enumerate(frame["trade_date"].tolist())
            }
            for code, frame in self._frames.items()
        }
        self._states: dict[str, _StagedPositionState] = {}
        self._audit = {
            "profit_activated_days": 0,
            "macd_divergence_signals": 0,
            "volume_exhaustion_signals": 0,
            "stage1_orders": 0,
            "stage1_fills": 0,
            "stage2_orders": 0,
            "stage2_fills": 0,
        }

    @property
    def audit(self) -> dict[str, int]:
        return dict(self._audit)

    def _new_state(
        self,
        ts_code: str,
        trade_date: date,
        position: Position,
        current_close: float,
    ) -> _StagedPositionState:
        entry_date = position.last_buy_date or trade_date
        frame = self._frames.get(ts_code)
        peak = current_close
        if frame is not None:
            price_field = "close" if "close" in frame else "continuous_close"
            prices = pd.to_numeric(frame[price_field], errors="coerce")
            mask = frame.trade_date.between(entry_date, trade_date)
            valid = prices.loc[mask].dropna()
            if not valid.empty:
                peak = float(valid.max())
        state = _StagedPositionState(
            entry_date=entry_date,
            initial_shares=int(position.total_shares),
            peak_close=peak,
        )
        self._states[ts_code] = state
        return state

    def _state_for(
        self,
        ts_code: str,
        trade_date: date,
        position: Position,
        current_close: float,
    ) -> _StagedPositionState:
        entry_date = position.last_buy_date or trade_date
        state = self._states.get(ts_code)
        if state is None or state.entry_date != entry_date:
            return self._new_state(ts_code, trade_date, position, current_close)
        return state

    def _reconcile_fill(
        self,
        state: _StagedPositionState,
        position: Position,
    ) -> None:
        if state.pending_stage is None or state.shares_before_pending is None:
            return
        if int(position.total_shares) >= state.shares_before_pending:
            return
        if state.pending_stage == 1:
            state.stage1_filled = True
            self._audit["stage1_fills"] += 1
        else:
            state.stage2_filled = True
            self._audit["stage2_fills"] += 1
        state.pending_stage = None
        state.shares_before_pending = None

    def _holding_days(self, ts_code: str, trade_date: date, entry_date: date) -> int:
        frame = self._frames.get(ts_code)
        if frame is None:
            return 0
        return int(frame.trade_date.between(entry_date, trade_date).sum())

    def _stage2_confirmed(self, frame: pd.DataFrame, index: int) -> bool:
        if index <= 0:
            return False
        previous = frame.iloc[index - 1]
        current = frame.iloc[index]
        required = (
            previous.get("continuous_close"),
            previous.get("__ma5"),
            current.get("continuous_close"),
            current.get("__ma5"),
            current.get("__dif"),
            current.get("__dea"),
        )
        if any(pd.isna(value) for value in required):
            return False
        return bool(
            float(previous["continuous_close"]) >= float(previous["__ma5"])
            and float(current["continuous_close"]) < float(current["__ma5"])
            and float(current["__dif"]) < float(current["__dea"])
        )

    def _macd_signal_after_entry(
        self,
        frame: pd.DataFrame,
        index: int,
        state: _StagedPositionState,
    ) -> bool:
        if not bool(frame.iloc[index].get("__confirmed_macd_top_divergence", False)):
            return False
        entry_index = self._date_indices[str(frame.iloc[index]["ts_code"])].get(
            state.entry_date
        )
        return bool(
            entry_index is not None
            and index - self.params.pivot_radius >= entry_index
        )

    def should_exit(
        self,
        ts_code: str,
        trade_date: date,
        position: Position,
        bar: pd.Series,
    ) -> ExitAction | None:
        frame = self._frames.get(ts_code)
        index = self._date_indices.get(ts_code, {}).get(trade_date)
        if frame is None or index is None or position.total_shares <= 0:
            return None

        current_close = float(bar.get("close", frame.iloc[index]["continuous_close"]))
        average_cost = float(position.average_cost)
        state = self._state_for(
            ts_code,
            trade_date,
            position,
            current_close,
        )
        self._reconcile_fill(state, position)
        state.peak_close = max(state.peak_close, current_close)

        if average_cost > 0 and current_close <= average_cost * (
            1.0 - self.params.stop_loss_pct
        ) + 1e-12:
            return ExitAction("stop_loss")
        if self._holding_days(ts_code, trade_date, state.entry_date) >= (
            self.params.max_holding_days
        ):
            return ExitAction("max_holding")
        if bool(bar.get("is_st_approx", False)):
            return ExitAction("st_approx")
        if state.pending_stage is not None:
            return None

        if (
            state.stage1_filled
            and not state.stage2_filled
            and state.stage1_signal_date is not None
            and trade_date > state.stage1_signal_date
            and self._stage2_confirmed(frame, index)
        ):
            state.pending_stage = 2
            state.shares_before_pending = int(position.total_shares)
            self._audit["stage2_orders"] += 1
            return ExitAction("ma5_macd_confirmation_stage2", 0.5)

        activated = bool(
            average_cost > 0
            and state.peak_close >= average_cost * (1.0 + self.params.activation_runup)
            and current_close > average_cost
        )
        if not activated or state.stage1_filled:
            return None
        self._audit["profit_activated_days"] += 1

        macd_signal = self._macd_signal_after_entry(frame, index, state)
        volume_signal = bool(frame.iloc[index].get("__volume_price_exhaustion", False))
        self._audit["macd_divergence_signals"] += int(macd_signal)
        self._audit["volume_exhaustion_signals"] += int(volume_signal)
        use_macd = macd_signal and self.variant in {ExitVariant.MACD, ExitVariant.UNION}
        use_volume = volume_signal and self.variant in {
            ExitVariant.VOLUME,
            ExitVariant.UNION,
        }
        if not use_macd and not use_volume:
            return None

        state.pending_stage = 1
        state.shares_before_pending = int(position.total_shares)
        state.stage1_signal_date = trade_date
        self._audit["stage1_orders"] += 1
        reason = (
            "macd_top_divergence_stage1"
            if use_macd
            else "volume_price_exhaustion_stage1"
        )
        return ExitAction(reason, 1.0 / 3.0)
