"""D23 sizing research: split initial entry and one confirmed add, without changing exit age."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
import argparse
import json
import math
from pathlib import Path
from typing import Any

import pandas as pd

from core.quant.analytics.metrics import compute_metrics
from core.quant.config import QuantSettings
from core.quant.contracts import OrderRequest, OrderSide, Signal
from core.quant.data.repository import QuantRepository
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.engine.costs import CostModel, shares_for_target
from core.quant.engine.events import entry_order
from core.quant.research.cash_breadth_reversal_backtest import _json_safe
from core.quant.research.matrix import (
    ENGINE_BAR_COLUMNS,
    _benchmark,
    closed_episode_rows,
    count_entry_signals,
    event_metrics,
)
from core.quant.research.reversal_matrix import add_signal_dates, yearly_event_rows
from core.quant.research.strategy_one_d19 import (
    FIXED_EXIT_PARAMS,
    RegimePositionCap,
    _prepare_candidates,
    _strategy_frame,
    apply_market_variant,
)
from core.quant.research.strategy_one_d21 import (
    _d21_warmup_start,
    apply_ranking_variant,
    build_rank_state,
    portfolio_segment_metrics,
)
from core.quant.research.strategy_one_d23 import (
    RecentCohortPositionCap,
    strategy_for_d23_variant,
)
from core.quant.research.strategy_one_optimization import (
    SEGMENTS,
    _StrategyOneExitRules,
    _segment_metrics,
)
from core.quant.research.strategy_one_unlimited import (
    DEFAULT_D23_MANIFEST,
    _sha256,
    validate_frozen_inputs,
)
from core.quant.service import _SignalExecutor, _reset_order_counter
from core.quant.strategy.evaluator import build_signal_frame


DEFAULT_OUTPUT = Path("research/backtests/2026-09-29-strategy-one-split-add")
VARIANTS = ("d23_baseline", "split5_only", "split5_confirm_add5")


def addition_engine_bars(factor_bars: pd.DataFrame, start: date) -> pd.DataFrame:
    """Keep D23 execution fields plus the adjusted high used by confirmation."""
    return factor_bars.loc[
        factor_bars.trade_date.ge(start), [*ENGINE_BAR_COLUMNS, "continuous_high"]
    ].copy()


@dataclass
class EntryState:
    signal_date: date
    signal_high: float
    first_fill_date: date | None = None
    first_fill_session: int | None = None
    add_requested: bool = False


class OriginalEntryExitRules(_StrategyOneExitRules):
    """Keep D23's 20-session clock anchored to the initial fill after adding."""

    def __init__(self, *args: Any, entry_states: dict[str, EntryState], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.entry_states = entry_states

    def _holding_days(self, ts_code: str, trade_date: date, position: Any) -> int:
        state = self.entry_states.get(ts_code)
        first_fill = state.first_fill_date if state is not None else None
        if first_fill is None:
            return super()._holding_days(ts_code, trade_date, position)
        frame = self._bars_by_code.get(ts_code)
        if frame is None or frame.empty:
            return 0
        return int(frame.trade_date.between(first_fill, trade_date).sum())


class SplitAddExecutor:
    """Halve the initial order, then add at most once after a causal breakout.

    The initial fill is observed at the next session's open. A confirmed add
    requires 1–5 *subsequent* sessions, a close above the signal candle high,
    and at least 3% unrealized gain. The add is submitted for the next open.
    """

    def __init__(
        self,
        raw_executor: Callable[[date, Any, Any], list[OrderRequest]],
        *,
        lot_size: int,
        add_enabled: bool,
        states: dict[str, EntryState] | None = None,
    ) -> None:
        if lot_size <= 0:
            raise ValueError("lot_size must be positive")
        self.raw_executor = raw_executor
        self.lot_size = lot_size
        self.add_enabled = add_enabled
        self.states = states if states is not None else {}
        self.session = -1
        self._audit = {
            "initial_orders": 0,
            "initial_skipped_small_lot": 0,
            "add_orders": 0,
        }

    @property
    def audit(self) -> dict[str, int]:
        return dict(self._audit)

    def _reconcile(self, trade_date: date, portfolio: Any) -> None:
        for ts_code, state in list(self.states.items()):
            position = portfolio.positions.get(ts_code)
            if position is None or position.total_shares <= 0:
                if trade_date > state.signal_date:
                    del self.states[ts_code]
                continue
            if state.first_fill_date is None:
                state.first_fill_date = position.last_buy_date
                state.first_fill_session = self.session

    def __call__(self, trade_date: date, portfolio: Any, market: Any) -> list[OrderRequest]:
        self.session += 1
        self._reconcile(trade_date, portfolio)
        raw_orders = self.raw_executor(trade_date, portfolio, market)
        orders: list[OrderRequest] = []
        pending_exits = {
            order.ts_code for order in raw_orders if order.side == OrderSide.SELL
        }
        for order in raw_orders:
            if order.side != OrderSide.BUY or order.reason != "entry":
                orders.append(order)
                continue
            half = (order.quantity // (2 * self.lot_size)) * self.lot_size
            if half <= 0:
                self._audit["initial_skipped_small_lot"] += 1
                continue
            bar = market.bar(trade_date, order.ts_code)
            if bar is None:
                continue
            high = float(bar["continuous_high"])
            if not math.isfinite(high) or high <= 0:
                continue
            self.states[order.ts_code] = EntryState(trade_date, high)
            self._audit["initial_orders"] += 1
            orders.append(replace(order, quantity=half))

        if not self.add_enabled:
            return orders
        for ts_code, state in self.states.items():
            if (
                state.first_fill_session is None
                or state.add_requested
                or ts_code in pending_exits
            ):
                continue
            age = self.session - state.first_fill_session
            if age < 1 or age > 5:
                continue
            position = portfolio.positions.get(ts_code)
            if position is None or position.total_shares <= 0:
                continue
            bar = market.bar(trade_date, ts_code)
            if bar is None or not bool(bar.get("is_entry_eligible", False)):
                continue
            close = float(bar["close"])
            adjusted_close = float(bar["continuous_close"])
            if (
                not math.isfinite(close)
                or not math.isfinite(adjusted_close)
                or close <= 0
                or adjusted_close <= state.signal_high
                or close < position.average_cost * 1.03
            ):
                continue
            equity = portfolio.equity(market.close_prices(trade_date, "close"))
            target = shares_for_target(equity, 0.05, close, self.lot_size)
            available_value = max(equity * 0.10 - position.total_shares * close, 0.0)
            cap = int(available_value / close / self.lot_size) * self.lot_size
            quantity = min(target, cap)
            if quantity <= 0:
                continue
            orders.append(entry_order(
                Signal(
                    ts_code=ts_code,
                    signal_date=trade_date,
                    side=OrderSide.BUY,
                    score=0.0,
                    reason="add_confirmation",
                ),
                trade_date,
                quantity,
                price_field="open",
            ))
            state.add_requested = True
            self._audit["add_orders"] += 1
        return orders


def run_study(
    *,
    output: Path = DEFAULT_OUTPUT,
    d23_manifest: Path = DEFAULT_D23_MANIFEST,
    settings: QuantSettings | None = None,
) -> dict[str, Any]:
    settings = settings or QuantSettings.from_env()
    manifest = json.loads(d23_manifest.read_text(encoding="utf-8"))
    cache = validate_frozen_inputs(manifest, settings)
    start = date.fromisoformat(manifest["period"]["start"])
    end = date.fromisoformat(manifest["period"]["end"])
    official = pd.read_csv(d23_manifest.parent / "comparison.csv")
    official = official.loc[official.candidate_id.eq("recent_cohort_any_loss_cap5")]
    if len(official) != 1:
        raise ValueError("official D23 comparison is not unique")

    repository = QuantRepository(settings.db_path, read_only=True)
    try:
        if repository.data_version() != manifest["inputs"]["database_version"]:
            raise ValueError("database version differs from frozen D23 run")
        spec = strategy_for_d23_variant("recent_cohort_any_loss_cap5")
        warmup = _d21_warmup_start(repository, spec, start)
        print("[addition] loading bars and signals", flush=True)
        factor_bars = repository.load_standard_bars(warmup, end)
        bars = addition_engine_bars(factor_bars, start)
        signal_frame = build_signal_frame(
            spec, factor_bars,
            cache_dir=settings.db_path.parent / "factor_cache",
        )
        market = repository.load_market_states(start, end, "market.v1")
        candidates = _prepare_candidates(pd.read_parquet(cache), market)
        market_gated = apply_market_variant(candidates, "union_low_mid_5slot")
        entry_keys = market_gated.loc[
            market_gated.entry_hit.fillna(False).astype(bool),
            ["ts_code", "trade_date"],
        ].drop_duplicates()
        rank_state = build_rank_state(factor_bars, entry_keys)
        ranked = apply_ranking_variant(market_gated, rank_state, "ma_depth_20")
        frame = _strategy_frame(signal_frame, ranked)
        signal_count = count_entry_signals(spec, frame, start)
        costs = CostModel.load_defaults()
        actions = CorporateActionBook(repository.load_corporate_actions(start, end))
        benchmark = _benchmark(repository, start, end)
        strong_only_dates = set(
            market_gated.loc[
                market_gated.strong_only_day.fillna(False).astype(bool),
                "trade_date",
            ]
        )

        output.mkdir(parents=True, exist_ok=True)
        comparisons: list[dict[str, Any]] = []
        yearly_rows: list[dict[str, Any]] = []
        for variant in VARIANTS:
            print(f"[addition] backtest {variant}", flush=True)
            states: dict[str, EntryState] = {}
            rules = (
                _StrategyOneExitRules(spec, frame, bars, params=FIXED_EXIT_PARAMS)
                if variant == "d23_baseline"
                else OriginalEntryExitRules(
                    spec, frame, bars, params=FIXED_EXIT_PARAMS,
                    entry_states=states,
                )
            )
            raw = _SignalExecutor(spec, frame, rules, costs)
            split: SplitAddExecutor | None = None
            if variant != "d23_baseline":
                split = SplitAddExecutor(
                    raw, lot_size=costs.lot_size,
                    add_enabled=variant == "split5_confirm_add5",
                    states=states,
                )
            provider = RecentCohortPositionCap(
                RegimePositionCap(split or raw, strong_only_dates),
                rule="any_loss",
            )
            _reset_order_counter()
            result = BacktestEngine(
                bars, 1_000_000.0, costs,
                valuation_field="close", corporate_actions=actions,
            ).run(provider)
            metrics = compute_metrics(
                result.equity_curve, result.fills,
                decisions=result.decisions, benchmark=benchmark,
                corporate_actions=result.corporate_actions,
            )
            trades = add_signal_dates(
                closed_episode_rows(result.fills, result.corporate_actions),
                result.orders, result.fills,
            )
            buy_fills = [fill for fill in result.fills if fill.side == OrderSide.BUY]
            metrics.update(event_metrics(
                trades, signal_count=signal_count,
                buy_event_count=len(buy_fills),
            ))
            metrics["initial_fill_count"] = sum(
                fill.reason == "entry" for fill in buy_fills
            )
            metrics["add_fill_count"] = sum(
                fill.reason == "add_confirmation" for fill in buy_fills
            )
            metrics.update({
                f"split_{name}": value
                for name, value in (split.audit if split else {}).items()
            })
            for segment, (segment_start, segment_end) in SEGMENTS.items():
                metrics.update({
                    f"{segment}_{name}": value for name, value in
                    _segment_metrics(trades, segment_start, segment_end).items()
                })
                metrics.update({
                    f"{segment}_{name}": value for name, value in
                    portfolio_segment_metrics(
                        result.equity_curve, segment_start, segment_end
                    ).items()
                })
            comparisons.append({"candidate_id": variant, **metrics})
            yearly_rows.extend(yearly_event_rows(variant, trades))
            candidate_dir = output / variant
            candidate_dir.mkdir(exist_ok=True)
            pd.DataFrame(trades).to_csv(candidate_dir / "trades.csv", index=False)
            result.equity_curve.reset_index().to_csv(
                candidate_dir / "equity.csv", index=False
            )

        comparison = pd.DataFrame(comparisons)
        baseline = comparison.iloc[0]
        expected = official.iloc[0]
        parity_fields = (
            "annualized_return", "max_drawdown", "sharpe",
            "closed_event_count", "average_event_return", "event_profit_factor",
        )
        parity = {
            field: abs(float(baseline[field]) - float(expected[field])) < 1e-8
            for field in parity_fields
        }
        if not all(parity.values()):
            raise ValueError(f"D23 baseline parity failed: {parity}")
        comparison.to_csv(output / "comparison.csv", index=False)
        pd.DataFrame(yearly_rows).to_csv(output / "yearly.csv", index=False)
        summary = {
            "version": "strategy-one-addition-study.v1",
            "status": "complete",
            "baseline_parity": parity,
            "period": manifest["period"],
            "database_version": repository.data_version(),
            "d23_manifest_sha256": _sha256(d23_manifest),
            "candidate_cache_sha256": _sha256(cache),
            "variants": list(VARIANTS),
            "comparison_sha256": _sha256(output / "comparison.csv"),
        }
        (output / "manifest.json").write_text(
            json.dumps(_json_safe(summary), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return summary
    finally:
        repository.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    print(json.dumps(_json_safe(run_study(output=args.output)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
