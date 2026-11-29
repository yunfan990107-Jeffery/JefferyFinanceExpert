"""Versioned calendar-aligned research labels, separate from legacy reports.

Continuous prices measure a reinvested-return proxy, not a corporate-action cash
ledger. Execution dates, entry cancellation, T+1 and unresolved exposure are
explicit. Eligibility is consulted only for signal/entry, never for held exits.
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from core.quant.engine.costs import CostModel

LABEL_VERSION = "calendar.holding.v1"


def build_calendar_labels(
    bars: pd.DataFrame,
    calendar,
    *,
    horizon: int = 20,
    signal_column: str | None = None,
    costs: CostModel | None = None,
    notional: float = 100_000,
    historical_fees: bool = True,
    delist_date: date | None = None,
) -> pd.DataFrame:
    """Label one stock; H counts exchange sessions after the signal close.

    Missing future rows remain on the calendar. Unresolved positions retain a
    -100% stress bound and a last-price mark; neither is a claimed sale price.
    """
    if horizon < 1 or notional <= 0:
        raise ValueError("horizon and notional must be positive")
    dates = pd.DatetimeIndex(calendar)
    if dates.has_duplicates or not dates.is_monotonic_increasing or len(dates) == 0:
        raise ValueError("calendar must be nonempty, unique and sorted")
    required = {"ts_code", "trade_date", "open", "close", "continuous_open",
                "continuous_close", "up_limit", "down_limit", "volume_shares",
                "is_entry_eligible", "is_tradable"}
    if not required.issubset(bars):
        raise ValueError(f"missing columns: {sorted(required - set(bars))}")
    if bars.ts_code.nunique() != 1:
        raise ValueError("labels require exactly one stock")
    work = bars.copy()
    work["trade_date"] = pd.to_datetime(work.trade_date)
    if work.trade_date.duplicated().any():
        raise ValueError("duplicate stock dates")
    work = work.set_index("trade_date").reindex(dates)
    n = len(dates)
    costs = costs or CostModel.load_defaults()
    code = str(bars.ts_code.iloc[0])

    def num(column):
        return pd.to_numeric(work[column], errors="coerce").to_numpy(dtype=float)

    def flag(column):
        return work[column].eq(True).to_numpy(dtype=bool)

    raw_open, raw_close = num("open"), num("close")
    adjusted_open, adjusted_close = num("continuous_open"), num("continuous_close")
    volume, up, down = num("volume_shares"), num("up_limit"), num("down_limit")
    tradable, eligible = flag("is_tradable"), flag("is_entry_eligible")
    alive = np.ones(n, dtype=bool) if pd.isna(delist_date) else dates < pd.Timestamp(delist_date)
    signals = eligible & tradable & alive & np.isfinite(adjusted_close) & (adjusted_close > 0)
    if signal_column:
        signals &= flag(signal_column)
    positions = np.flatnonzero(signals)
    count = len(positions)
    if count == 0:
        return pd.DataFrame()
    entry_positions = positions + 1
    target_positions = positions + horizon
    entry = np.minimum(entry_positions, n - 1)
    target = np.minimum(target_positions, n - 1)
    status = np.full(count, "pending", dtype=object)
    status[entry_positions >= n] = "tail_censored"
    available = (tradable & alive & np.isfinite(raw_open) & (raw_open > 0)
                 & np.isfinite(adjusted_open) & (adjusted_open > 0)
                 & np.isfinite(up) & np.isfinite(down) & (volume > 0))
    status[(status == "pending") & ~available[entry]] = "entry_unavailable"
    status[(status == "pending") & ~eligible[entry]] = "entry_ineligible"
    status[(status == "pending") & (raw_open[entry] >= up[entry] - 1e-8)] = "entry_limit_up"
    buy_price = raw_open[entry] * (1 + costs.slippage_rate)
    valid_buy = np.isfinite(buy_price) & (buy_price > 0)
    quantity = np.full(count, costs.lot_size, dtype=float)
    quantity[valid_buy] = np.maximum(
        costs.lot_size,
        np.floor(notional / buy_price[valid_buy] / costs.lot_size) * costs.lot_size,
    )
    status[(status == "pending") & (quantity > volume[entry] * costs.max_volume_participation)] = "entry_capacity"
    entered = status == "pending"
    status[entered & (target_positions >= n)] = "tail_censored"

    sellable = (tradable & alive & np.isfinite(raw_close) & (raw_close > 0)
                & np.isfinite(adjusted_close) & (adjusted_close > 0)
                & np.isfinite(down) & (raw_close > down + 1e-8) & (volume > 0))
    next_sell = np.minimum.accumulate(np.where(sellable, np.arange(n), n)[::-1])[::-1]
    exits = next_sell[target].copy()
    # Individual capacity can differ by entry notional; only retry rare failures.
    pending = np.flatnonzero(status == "pending")
    for i in pending:
        j = exits[i]
        while j < n and quantity[i] > volume[j] * costs.max_volume_participation:
            j = next_sell[j + 1] if j + 1 < n else n
        exits[i] = j
    unresolved = entered & (exits >= n) & (target_positions < n)
    status[unresolved] = "unresolved_exit"
    if pd.notna(delist_date) and pd.Timestamp(delist_date) <= dates[-1]:
        status[entered & ((exits >= n) | (target_positions >= n))] = "delisted_unresolved"
    closed = (status == "pending") & (exits < n)
    status[closed] = "closed" if horizon >= 2 else "t_plus_one_diagnostic"
    exit_index = np.minimum(exits, n - 1)
    gross = np.full(count, np.nan)
    net = np.full(count, np.nan)
    changed = np.zeros(count, dtype=bool)
    valid = np.flatnonzero(closed)
    if len(valid):
        e, x = entry[valid], exit_index[valid]
        ratio = adjusted_close[x] / adjusted_open[e]
        gross[valid] = (ratio - 1) * 100
        changed[valid] = ~np.isclose(adjusted_close[x] / raw_close[x], adjusted_open[e] / raw_open[e])
        entry_cash = quantity[valid] * buy_price[valid]
        # Equivalent reinvested exposure; clearly labelled separately from cash accounting.
        exit_cash = quantity[valid] * raw_open[e] * ratio * (1 - costs.slippage_rate)
        if historical_fees:
            transfer_buy = np.where(dates[e] < pd.Timestamp("2022-04-29"), .00002, .00001)
            transfer_sell = np.where(dates[x] < pd.Timestamp("2022-04-29"), .00002, .00001)
            stamp = np.where(dates[x] < pd.Timestamp("2023-08-28"), .001, .0005)
        else:
            transfer_buy = transfer_sell = costs.transfer_fee_rate
            stamp = costs.stamp_duty_rate
        buy_fees = np.maximum(costs.min_commission, entry_cash * costs.commission_rate) + entry_cash * transfer_buy
        sell_fees = np.maximum(costs.min_commission, exit_cash * costs.commission_rate) + exit_cash * (transfer_sell + stamp)
        net[valid] = ((exit_cash - sell_fees) / (entry_cash + buy_fees) - 1) * 100

    marks = np.full(count, np.nan)
    finite_close = np.flatnonzero(np.isfinite(adjusted_close) & (adjusted_close > 0) & alive)
    if len(finite_close):
        last = finite_close[-1]
        markable = entered & ~closed & (entry <= last)
        marks[markable] = (adjusted_close[last] / adjusted_open[entry[markable]] - 1) * 100
    result = pd.DataFrame({
        "ts_code": code, "signal_date": dates[positions], "horizon": horizon,
        "entry_date": pd.Series(dates[entry]).where(entry_positions < n),
        "target_date": pd.Series(dates[target]).where(target_positions < n),
        "exit_date": pd.Series(dates[exit_index]).where(closed),
        "exit_delay_sessions": np.where(closed, exits - target_positions, np.nan),
        "status": status, "entered": entered, "executable": closed & (horizon >= 2),
        "gross_return_pct": gross, "net_return_pct": net,
        "loss_bound_pct": np.where(entered & ~closed, -100.0, np.nan),
        "last_mark_return_pct": marks, "adjustment_changed": changed,
        "quantity": quantity, "entry_notional": quantity * buy_price,
    })
    result["event_id"] = code + ":" + result.signal_date.dt.strftime("%Y%m%d")
    return result


def purged_periods(events: pd.DataFrame) -> pd.Series:
    """Assign historical reporting windows, purge outcomes crossing boundaries."""
    signals = pd.to_datetime(events.signal_date)
    ends = pd.to_datetime(events.exit_date)
    result = pd.Series("out_of_range", index=events.index)
    for name, start, stop in (
        ("discovery", "2016-01-01", "2021-01-01"),
        ("validation", "2021-01-01", "2024-01-01"),
        ("retrospective_test", "2024-01-01", None),
    ):
        selected = signals.ge(start) & (signals.lt(stop) if stop else True)
        result.loc[selected] = name
        if stop:
            result.loc[selected & (ends.ge(stop) | ends.isna())] = "boundary_purged"
    return result
