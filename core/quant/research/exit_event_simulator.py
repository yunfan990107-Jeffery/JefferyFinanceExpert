"""Pure event-level simulation primitives for exit-strategy research.

This module intentionally does not read databases or write artifacts.  It keeps
the frozen entry-event contract separate from research orchestration so every
exit variant can be evaluated against the same cohort.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

import pandas as pd

from core.quant.contracts import OrderSide, RejectReason
from core.quant.engine.constraints import check_tradability
from core.quant.engine.costs import CostModel, shares_for_target
from core.quant.strategy.zg_exit import white_line, yellow_line


PRICE_PANELS = ("same_close", "next_open")
EXIT_VARIANTS = (
    "fixed_h5",
    "fixed_h10",
    "fixed_h20",
    "zg_3221_no_timeout",
    "ma_confirmed_break",
    "zg_3221_no_timeout_plus_ma",
)


@dataclass(frozen=True)
class ExitEvent:
    event_id: str
    ts_code: str
    signal_date: date
    signal_position: int


@dataclass(frozen=True)
class EntryState:
    entry_index: int
    signal_index: int
    entry_date: date
    average_cost: float
    initial_quantity: int
    signal_low: float


@dataclass(frozen=True)
class ExitInstruction:
    reason: str
    fraction: float = 1.0


@dataclass(frozen=True)
class ExitLeg:
    trade_date: date
    reference_price: float
    fill_price: float
    quantity: int
    fees: float
    reason: str
    cumulative_initial_fraction: float


@dataclass(frozen=True)
class EventFillDecision:
    leg: ExitLeg | None
    reject_reason: str | None = None


@dataclass
class ExitOutcome:
    event_id: str
    ts_code: str
    signal_date: date
    price_panel: str
    exit_variant: str
    entry_date: date | None = None
    entry_price: float | None = None
    initial_quantity: int = 0
    legs: list[ExitLeg] = field(default_factory=list)
    remaining_quantity: int = 0
    exit_date: date | None = None
    exit_reason: str | None = None
    holding_days: int | None = None
    gross_return_pct: float | None = None
    net_return_pct: float | None = None
    mfe_pct: float | None = None
    mae_pct: float | None = None
    total_fees: float = 0.0
    reject_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["legs"] = [asdict(leg) for leg in self.legs]
        return payload


def prepare_exit_frames(bars: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Precompute all exit-only indicators independently for each security."""
    frames: dict[str, pd.DataFrame] = {}
    ordered = bars.sort_values(["ts_code", "trade_date"], kind="stable")
    for ts_code, raw in ordered.groupby("ts_code", sort=False, observed=True):
        frame = raw.reset_index(drop=True).copy()
        close = pd.to_numeric(frame["continuous_close"], errors="coerce")
        volume = pd.to_numeric(frame["volume_shares"], errors="coerce")
        frame["__ma5"] = close.rolling(5, min_periods=5).mean()
        frame["__ma20"] = close.rolling(20, min_periods=20).mean()
        frame["__white"] = white_line(close)
        frame["__yellow"] = yellow_line(close)
        frame["__prior_volume_5"] = volume.shift(1).rolling(5).mean()
        frame["__rolling_high_20"] = pd.to_numeric(
            frame["high"], errors="coerce"
        ).rolling(20, min_periods=20).max()
        frame["__didi_stop"] = (
            (frame["continuous_close"].shift(1) < frame["continuous_open"].shift(1))
            & (frame["continuous_close"] < frame["continuous_open"])
            & (frame["continuous_close"] < frame["continuous_low"].shift(1))
        ).fillna(False)

        raw_close = pd.to_numeric(frame["close"], errors="coerce")
        raw_open = pd.to_numeric(frame["open"], errors="coerce")
        pre_close = pd.to_numeric(frame["pre_close"], errors="coerce")
        decline = (pre_close - raw_close) / pre_close.replace(0.0, pd.NA) * 100.0
        frame["__s1_bearish"] = (
            (decline >= 3.0)
            & (raw_close < raw_open)
            & (volume >= frame["__prior_volume_5"] * 1.5)
        ).fillna(False)
        body = (raw_close / raw_open.replace(0.0, pd.NA) - 1.0).abs() * 100.0
        frame["__s1_doji"] = (
            (pd.to_numeric(frame["high"], errors="coerce") >= frame["__rolling_high_20"])
            & (body <= 1.0)
            & (volume >= frame["__prior_volume_5"] * 1.5)
        ).fillna(False)
        usable = (
            frame["is_tradable"].fillna(False).astype(bool)
            & pd.to_numeric(frame["continuous_open"], errors="coerce").notna()
            & pd.to_numeric(frame["continuous_close"], errors="coerce").notna()
        )
        usable_positions = frame.index[usable].to_numpy(dtype=int)
        for horizon in (5, 10, 20):
            targets = pd.Series(-1, index=frame.index, dtype="int64")
            if len(usable_positions) > horizon:
                targets.iloc[usable_positions[:-horizon]] = usable_positions[horizon:]
            frame[f"__target_{horizon}"] = targets
        frame["__tradable_cumsum"] = (
            frame["is_tradable"].fillna(False).astype(bool).astype(int).cumsum()
        )
        frames[str(ts_code)] = frame
    return frames


def execute_event_fill(
    side: OrderSide,
    bar: pd.Series,
    requested_quantity: int,
    costs: CostModel,
    *,
    price_field: str,
    reason: str,
    cumulative_initial_fraction: float = 0.0,
) -> EventFillDecision:
    """Fill one event-study order with the production tradability semantics."""
    reject = check_tradability(
        side,
        bar,
        quantity=requested_quantity,
        lot_size=costs.lot_size,
        price_field=price_field,
        position_shares=requested_quantity if side is OrderSide.SELL else None,
    )
    if reject is not None:
        return EventFillDecision(None, reject.value)

    volume = pd.to_numeric(pd.Series([bar.get("volume_shares")]), errors="coerce").iloc[0]
    if pd.isna(volume):
        return EventFillDecision(None, RejectReason.DATA_QUALITY.value)
    capacity = int(float(volume) * costs.max_volume_participation // costs.lot_size)
    capacity *= costs.lot_size
    quantity = min(int(requested_quantity), capacity)
    if quantity <= 0:
        return EventFillDecision(None, RejectReason.VOLUME_CAPACITY.value)

    reference_price = float(bar[price_field])
    fill_price = costs.fill_price(side, reference_price)
    fees = costs.costs(side, fill_price, quantity)
    return EventFillDecision(
        ExitLeg(
            trade_date=bar["trade_date"],
            reference_price=reference_price,
            fill_price=fill_price,
            quantity=quantity,
            fees=fees.total,
            reason=reason,
            cumulative_initial_fraction=float(cumulative_initial_fraction),
        )
    )


@dataclass
class MAExitState:
    ma5_below_days: int = 0
    ma20_below_days: int = 0
    ma5_armed: bool = False
    ma20_armed: bool = False


@dataclass
class ZG3221State:
    peak_close: float
    had_profit: bool = False
    stood_above_white: bool = False
    take_profit_stage: int = 0


def update_ma_confirmed_break(
    frame: pd.DataFrame, index: int, state: MAExitState
) -> str | None:
    """Return when one MA has stayed broken for two consecutive closes."""
    if index <= 0:
        return None
    close = float(frame.at[index, "continuous_close"])
    previous_close = float(frame.at[index - 1, "continuous_close"])
    for period in (5, 20):
        column = f"__ma{period}"
        current_ma = frame.at[index, column]
        previous_ma = frame.at[index - 1, column]
        if pd.isna(current_ma) or pd.isna(previous_ma):
            continue
        armed_name = f"ma{period}_armed"
        days_name = f"ma{period}_below_days"
        crossed = previous_close >= float(previous_ma) and close < float(current_ma)
        if crossed:
            setattr(state, armed_name, True)
            setattr(state, days_name, 1)
        elif getattr(state, armed_name) and close < float(current_ma):
            setattr(state, days_name, getattr(state, days_name) + 1)
        elif close >= float(current_ma):
            setattr(state, armed_name, False)
            setattr(state, days_name, 0)
        if getattr(state, armed_name) and getattr(state, days_name) >= 2:
            return f"ma{period}_break_confirmed"
    return None


def _crossed_below_white(
    frame: pd.DataFrame,
    index: int,
    entry_index: int,
    state: ZG3221State,
) -> bool:
    if index <= entry_index:
        return False
    previous_close = float(frame.at[index - 1, "continuous_close"])
    previous_white = float(frame.at[index - 1, "__white"])
    close = float(frame.at[index, "continuous_close"])
    white = float(frame.at[index, "__white"])
    if previous_close >= previous_white:
        state.stood_above_white = True
    crossed = state.stood_above_white and previous_close >= previous_white and close < white
    if close >= white:
        state.stood_above_white = True
    return crossed


def evaluate_3221_no_timeout(
    frame: pd.DataFrame,
    index: int,
    entry: EntryState,
    state: ZG3221State,
) -> ExitInstruction | None:
    """Evaluate the production 3221 ordering with the four-day timeout removed."""
    row = frame.iloc[index]
    close = float(row["continuous_close"])
    state.peak_close = max(state.peak_close, close)
    if bool(row["is_st_approx"]):
        return ExitInstruction("st_approx")
    if close < entry.signal_low:
        return ExitInstruction("signal_candle_stop")
    yellow = row["__yellow"]
    if pd.notna(yellow) and close < float(yellow):
        return ExitInstruction("yellow_line_break")
    if _crossed_below_white(frame, index, entry.entry_index, state):
        return ExitInstruction("white_line_break")

    state.had_profit = state.had_profit or state.peak_close > entry.average_cost
    if state.had_profit and close <= entry.average_cost:
        return ExitInstruction("profit_back_to_cost")
    if bool(row["__didi_stop"]):
        return ExitInstruction("didi_stop")
    if bool(row["__s1_bearish"]):
        return ExitInstruction("s1_volume_bearish")
    if bool(row["__s1_doji"]):
        return ExitInstruction("s1_high_volume_doji")

    gain = close / entry.average_cost - 1.0
    targets = (0.20, 0.35, 0.51875)
    target_stage = sum(gain + 1e-9 >= target for target in targets)
    if target_stage <= state.take_profit_stage:
        return None
    cumulative = (0.0, 0.30, 0.50, 0.70)
    previous_sold = cumulative[state.take_profit_stage]
    target_sold = cumulative[target_stage]
    fraction = (target_sold - previous_sold) / (1.0 - previous_sold)
    state.take_profit_stage = target_stage
    return ExitInstruction(f"take_profit_3221_stage_{target_stage}", fraction)


def _usable_positions(frame: pd.DataFrame) -> list[int]:
    usable = (
        frame["is_tradable"].fillna(False).astype(bool)
        & pd.to_numeric(frame["continuous_open"], errors="coerce").notna()
        & pd.to_numeric(frame["continuous_close"], errors="coerce").notna()
    )
    return frame.index[usable].astype(int).tolist()


def _locate_event(frame: pd.DataFrame, event: ExitEvent) -> int:
    position = int(event.signal_position)
    if 0 <= position < len(frame) and frame.at[position, "trade_date"] == event.signal_date:
        return position
    dates = frame["trade_date"].to_numpy()
    position = int(dates.searchsorted(event.signal_date))
    if position >= len(dates) or dates[position] != event.signal_date:
        raise ValueError(f"event date is not unique in {event.ts_code}: {event.signal_date}")
    return position


def _target_index(frame: pd.DataFrame, signal_index: int, horizon: int) -> int | None:
    target_column = f"__target_{horizon}"
    if target_column in frame:
        target = int(frame.at[signal_index, target_column])
        return target if target >= 0 else None
    usable = _usable_positions(frame)
    try:
        signal_rank = usable.index(signal_index)
    except ValueError:
        return None
    target_rank = signal_rank + horizon
    return usable[target_rank] if target_rank < len(usable) else None


def _rejected_outcome(
    event: ExitEvent,
    price_panel: str,
    exit_variant: str,
    reason: str,
) -> ExitOutcome:
    return ExitOutcome(
        event_id=event.event_id,
        ts_code=event.ts_code,
        signal_date=event.signal_date,
        price_panel=price_panel,
        exit_variant=exit_variant,
        reject_reason=reason,
    )


def _entry_decision(
    frame: pd.DataFrame,
    signal_index: int,
    price_panel: str,
    entry_notional: float,
    costs: CostModel,
    stop_index: int,
) -> tuple[int, EventFillDecision] | None:
    start = signal_index if price_panel == "same_close" else signal_index + 1
    price_field = "continuous_close" if price_panel == "same_close" else "continuous_open"
    for index in range(start, min(stop_index, len(frame) - 1) + 1):
        if price_panel == "same_close" and index != signal_index:
            break
        price = float(frame.at[index, price_field])
        quantity = shares_for_target(entry_notional, 1.0, price, costs.lot_size)
        decision = execute_event_fill(
            OrderSide.BUY,
            frame.iloc[index],
            quantity,
            costs,
            price_field=price_field,
            reason="entry",
        )
        if decision.leg is not None:
            return index, decision
    return None


def _execute_requested_exit(
    frame: pd.DataFrame,
    start_index: int,
    requested_quantity: int,
    initial_quantity: int,
    previously_sold: int,
    costs: CostModel,
    *,
    price_field: str,
    reason: str,
) -> tuple[list[ExitLeg], int]:
    legs: list[ExitLeg] = []
    remaining_request = requested_quantity
    for index in range(max(start_index, 0), len(frame)):
        decision = execute_event_fill(
            OrderSide.SELL,
            frame.iloc[index],
            remaining_request,
            costs,
            price_field=price_field,
            reason=reason,
            cumulative_initial_fraction=(previously_sold + requested_quantity - remaining_request)
            / initial_quantity,
        )
        if decision.leg is None:
            continue
        leg = decision.leg
        remaining_request -= leg.quantity
        cumulative = (
            previously_sold + requested_quantity - remaining_request
        ) / initial_quantity
        legs.append(
            ExitLeg(
                trade_date=leg.trade_date,
                reference_price=leg.reference_price,
                fill_price=leg.fill_price,
                quantity=leg.quantity,
                fees=leg.fees,
                reason=leg.reason,
                cumulative_initial_fraction=cumulative,
            )
        )
        if remaining_request <= 0:
            break
    return legs, remaining_request


def _execute_full_exit(
    frame: pd.DataFrame,
    start_index: int,
    quantity: int,
    costs: CostModel,
    *,
    price_field: str,
    reason: str,
) -> tuple[list[ExitLeg], int]:
    return _execute_requested_exit(
        frame,
        start_index,
        quantity,
        quantity,
        0,
        costs,
        price_field=price_field,
        reason=reason,
    )


def _complete_outcome(
    event: ExitEvent,
    price_panel: str,
    exit_variant: str,
    frame: pd.DataFrame,
    signal_index: int,
    entry_index: int,
    entry_leg: ExitLeg,
    exit_legs: list[ExitLeg],
    remaining: int,
    forced_index: int,
) -> ExitOutcome:
    if not exit_legs or remaining > 0:
        return _rejected_outcome(event, price_panel, exit_variant, "incomplete_exit")
    initial_quantity = entry_leg.quantity
    entry_reference = entry_leg.reference_price * initial_quantity
    entry_cash = entry_leg.fill_price * initial_quantity + entry_leg.fees
    gross_proceeds = sum(leg.reference_price * leg.quantity for leg in exit_legs)
    net_proceeds = sum(leg.fill_price * leg.quantity - leg.fees for leg in exit_legs)
    path = frame.iloc[signal_index + 1 : forced_index + 1]
    mfe = (
        float(path["continuous_high"].max()) / entry_leg.reference_price - 1.0
        if not path.empty
        else 0.0
    )
    mae = (
        float(path["continuous_low"].min()) / entry_leg.reference_price - 1.0
        if not path.empty
        else 0.0
    )
    exit_date = exit_legs[-1].trade_date
    dates = frame["trade_date"].to_numpy()
    exit_index = int(dates.searchsorted(exit_date))
    entry_fill_index = int(dates.searchsorted(entry_leg.trade_date))
    if "__tradable_cumsum" in frame:
        before = frame.at[entry_fill_index - 1, "__tradable_cumsum"] if entry_fill_index > 0 else 0
        holding_days = int(frame.at[exit_index, "__tradable_cumsum"] - before)
    else:
        holding_days = int(
            frame.loc[
                (frame["trade_date"] >= entry_leg.trade_date)
                & (frame["trade_date"] <= exit_date)
                & frame["is_tradable"].fillna(False).astype(bool)
            ].shape[0]
        )
    return ExitOutcome(
        event_id=event.event_id,
        ts_code=event.ts_code,
        signal_date=event.signal_date,
        price_panel=price_panel,
        exit_variant=exit_variant,
        entry_date=entry_leg.trade_date,
        entry_price=entry_leg.fill_price,
        initial_quantity=initial_quantity,
        legs=exit_legs,
        remaining_quantity=0,
        exit_date=exit_date,
        exit_reason=exit_legs[-1].reason,
        holding_days=holding_days,
        gross_return_pct=(gross_proceeds / entry_reference - 1.0) * 100.0,
        net_return_pct=(net_proceeds / entry_cash - 1.0) * 100.0,
        mfe_pct=mfe * 100.0,
        mae_pct=mae * 100.0,
        total_fees=entry_leg.fees + sum(leg.fees for leg in exit_legs),
    )


def _dynamic_exit_path(
    frame: pd.DataFrame,
    entry: EntryState,
    entry_leg: ExitLeg,
    forced_index: int,
    price_panel: str,
    exit_variant: str,
    costs: CostModel,
) -> tuple[list[ExitLeg], int]:
    remaining = entry.initial_quantity
    legs: list[ExitLeg] = []
    use_zg = exit_variant in {
        "zg_3221_no_timeout",
        "zg_3221_no_timeout_plus_ma",
    }
    use_ma = exit_variant in {
        "ma_confirmed_break",
        "zg_3221_no_timeout_plus_ma",
    }
    zg_state = ZG3221State(peak_close=entry_leg.reference_price)
    ma_state = MAExitState()
    index = entry.entry_index + 1
    while index <= forced_index and remaining > 0:
        zg_action = (
            evaluate_3221_no_timeout(frame, index, entry, zg_state)
            if use_zg
            else None
        )
        ma_reason = update_ma_confirmed_break(frame, index, ma_state) if use_ma else None

        action: ExitInstruction | None = None
        if zg_action is not None and zg_action.fraction >= 1.0:
            action = zg_action
        elif ma_reason is not None:
            action = ExitInstruction(ma_reason)
        elif zg_action is not None:
            action = zg_action
        if action is None:
            index += 1
            continue

        if action.fraction >= 1.0:
            requested = remaining
        elif action.reason.startswith("take_profit_3221_stage_"):
            stage = int(action.reason.rsplit("_", 1)[-1])
            cumulative_target = {1: 0.30, 2: 0.50, 3: 0.70}[stage]
            target_sold = int(
                entry.initial_quantity * cumulative_target / costs.lot_size
            )
            target_sold *= costs.lot_size
            sold_before = entry.initial_quantity - remaining
            requested = min(max(target_sold - sold_before, 0), remaining)
        else:
            requested = int(remaining * action.fraction // costs.lot_size)
            requested *= costs.lot_size
        if requested <= 0:
            index += 1
            continue
        start_index = index if price_panel == "same_close" else index + 1
        price_field = "continuous_close" if price_panel == "same_close" else "continuous_open"
        sold_before = entry.initial_quantity - remaining
        new_legs, unfilled = _execute_requested_exit(
            frame,
            start_index,
            requested,
            entry.initial_quantity,
            sold_before,
            costs,
            price_field=price_field,
            reason=action.reason,
        )
        sold = requested - unfilled
        remaining -= sold
        legs.extend(new_legs)
        if action.fraction >= 1.0 or unfilled > 0:
            break
        if new_legs:
            filled_index = _locate_event(
                frame,
                ExitEvent("fill", "", new_legs[-1].trade_date, 0),
            )
            index = filled_index + 1
        else:
            index += 1

    if remaining > 0:
        start_index = forced_index if price_panel == "same_close" else forced_index + 1
        if legs:
            last_fill_index = int(
                frame["trade_date"].to_numpy().searchsorted(legs[-1].trade_date)
            )
            start_index = max(start_index, last_fill_index + 1)
        price_field = "continuous_close" if price_panel == "same_close" else "continuous_open"
        forced_legs, unfilled = _execute_requested_exit(
            frame,
            start_index,
            remaining,
            entry.initial_quantity,
            entry.initial_quantity - remaining,
            costs,
            price_field=price_field,
            reason="study_horizon_20",
        )
        remaining = unfilled
        legs.extend(forced_legs)
    return legs, remaining


def simulate_event(
    frame: pd.DataFrame,
    event: ExitEvent,
    price_panel: str,
    exit_variant: str,
    costs: CostModel,
    *,
    entry_notional: float = 100_000.0,
    max_horizon: int = 20,
) -> ExitOutcome:
    """Simulate one frozen event without admitting later entry signals."""
    if price_panel not in PRICE_PANELS:
        raise ValueError(f"unsupported price panel: {price_panel}")
    if exit_variant not in EXIT_VARIANTS:
        raise ValueError(f"unsupported exit variant: {exit_variant}")
    signal_index = _locate_event(frame, event)
    forced_index = _target_index(frame, signal_index, max_horizon)
    if forced_index is None:
        return _rejected_outcome(event, price_panel, exit_variant, "incomplete_horizon")
    entry = _entry_decision(
        frame, signal_index, price_panel, entry_notional, costs, forced_index
    )
    if entry is None or entry[1].leg is None:
        return _rejected_outcome(event, price_panel, exit_variant, "entry_unfilled")
    entry_index, entry_decision = entry
    entry_leg = entry_decision.leg

    if exit_variant.startswith("fixed_h"):
        horizon = int(exit_variant.removeprefix("fixed_h"))
        exit_index = _target_index(frame, signal_index, horizon)
        if exit_index is None:
            return _rejected_outcome(event, price_panel, exit_variant, "incomplete_horizon")
        if entry_index >= exit_index:
            return _rejected_outcome(
                event, price_panel, exit_variant, "entry_after_exit_horizon"
            )
        exit_legs, remaining = _execute_full_exit(
            frame,
            exit_index,
            entry_leg.quantity,
            costs,
            price_field="continuous_close",
            reason=exit_variant,
        )
        return _complete_outcome(
            event,
            price_panel,
            exit_variant,
            frame,
            signal_index,
            entry_index,
            entry_leg,
            exit_legs,
            remaining,
            forced_index,
        )

    if entry_index >= forced_index:
        return _rejected_outcome(
            event, price_panel, exit_variant, "entry_after_exit_horizon"
        )
    average_cost = (
        entry_leg.fill_price * entry_leg.quantity + entry_leg.fees
    ) / entry_leg.quantity
    entry_state = EntryState(
        entry_index=entry_index,
        signal_index=signal_index,
        entry_date=entry_leg.trade_date,
        average_cost=average_cost,
        initial_quantity=entry_leg.quantity,
        signal_low=float(frame.at[signal_index, "continuous_low"]),
    )
    exit_legs, remaining = _dynamic_exit_path(
        frame,
        entry_state,
        entry_leg,
        forced_index,
        price_panel,
        exit_variant,
        costs,
    )
    return _complete_outcome(
        event,
        price_panel,
        exit_variant,
        frame,
        signal_index,
        entry_index,
        entry_leg,
        exit_legs,
        remaining,
        forced_index,
    )


def simulate_event_variants(
    frame: pd.DataFrame,
    event: ExitEvent,
    price_panel: str,
    costs: CostModel,
    *,
    entry_notional: float = 100_000.0,
    max_horizon: int = 20,
) -> list[ExitOutcome]:
    """Replay every exit variant while sharing one entry fill and horizon lookup."""
    if price_panel not in PRICE_PANELS:
        raise ValueError(f"unsupported price panel: {price_panel}")
    signal_index = _locate_event(frame, event)
    forced_index = _target_index(frame, signal_index, max_horizon)
    if forced_index is None:
        return [
            _rejected_outcome(event, price_panel, variant, "incomplete_horizon")
            for variant in EXIT_VARIANTS
        ]
    entry = _entry_decision(
        frame, signal_index, price_panel, entry_notional, costs, forced_index
    )
    if entry is None or entry[1].leg is None:
        return [
            _rejected_outcome(event, price_panel, variant, "entry_unfilled")
            for variant in EXIT_VARIANTS
        ]
    entry_index, entry_decision = entry
    entry_leg = entry_decision.leg
    average_cost = (
        entry_leg.fill_price * entry_leg.quantity + entry_leg.fees
    ) / entry_leg.quantity
    entry_state = EntryState(
        entry_index=entry_index,
        signal_index=signal_index,
        entry_date=entry_leg.trade_date,
        average_cost=average_cost,
        initial_quantity=entry_leg.quantity,
        signal_low=float(frame.at[signal_index, "continuous_low"]),
    )
    outcomes: list[ExitOutcome] = []
    for variant in EXIT_VARIANTS:
        if variant.startswith("fixed_h"):
            horizon = int(variant.removeprefix("fixed_h"))
            exit_index = _target_index(frame, signal_index, horizon)
            if exit_index is None:
                outcomes.append(
                    _rejected_outcome(event, price_panel, variant, "incomplete_horizon")
                )
                continue
            if entry_index >= exit_index:
                outcomes.append(
                    _rejected_outcome(
                        event, price_panel, variant, "entry_after_exit_horizon"
                    )
                )
                continue
            legs, remaining = _execute_full_exit(
                frame,
                exit_index,
                entry_leg.quantity,
                costs,
                price_field="continuous_close",
                reason=variant,
            )
        else:
            if entry_index >= forced_index:
                outcomes.append(
                    _rejected_outcome(
                        event, price_panel, variant, "entry_after_exit_horizon"
                    )
                )
                continue
            legs, remaining = _dynamic_exit_path(
                frame,
                entry_state,
                entry_leg,
                forced_index,
                price_panel,
                variant,
                costs,
            )
        outcomes.append(
            _complete_outcome(
                event,
                price_panel,
                variant,
                frame,
                signal_index,
                entry_index,
                entry_leg,
                legs,
                remaining,
                forced_index,
            )
        )
    return outcomes
