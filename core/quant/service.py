"""Quant application service: orchestrates data, factors, strategy, engine
and analytics into runnable workflows.

The service is a thin orchestrator. Factor math lives in ``factors``, order
lifecycle in ``engine``, statistics in ``analytics`` and persistence in the
Q1 repository. The only business logic implemented here is the signal
execution layer (candidate selection, exit profiles, position sizing) that
no lower package owns, plus the run lifecycle.
"""

from __future__ import annotations

import datetime as dt
import json
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Mapping, Sequence

import pandas as pd

from core.quant.analytics.metrics import compute_metrics
from core.quant.analytics.optimizer import (
    select_robust,
    walk_forward_optimize,
)
from core.quant.analytics.report import build_report, to_json
from core.quant.config import QuantSettings
from core.quant.contracts import OrderRequest, OrderSide, Signal
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.engine.costs import CostModel, shares_for_target
from core.quant.engine.events import entry_order, risk_exit_order
from core.quant.engine.portfolio import Position
from core.quant.errors import QuantError
from core.quant.strategy.evaluator import (
    build_signal_frame,
    evaluate_entry,
    evaluate_exit,
)
from core.quant.strategy.loader import load_strategy, run_identity
from core.quant.strategy.models import StrategySpec
from core.quant.strategy.zg_exit import (
    BRICK_EXIT_DEFAULTS,
    BRICK_ULTRASHORT_V2_DEFAULTS,
    BRICK_3221_ULTRASHORT_DEFAULTS,
    EXIT_3221_DEFAULTS,
    STANDARD_EXIT_V2_DEFAULTS,
    SWING_EXIT_DEFAULTS,
    ExitAction,
    ZGExitRules,
)

# 导入即注册内置因子。
from core.quant import factors  # noqa: F401

ENGINE_VERSION = "1.0.0"
DEFAULT_INITIAL_CAPITAL = 1_000_000.0

#: 基准退出策略的初始参数（设计书 §9.4 统一基线，可被单股寻优覆盖）。
DEFAULT_EXIT_PARAMS: dict[str, dict[str, Any]] = {
    "trend_risk_v1": {
        "ma20_break_days": 2,
        "stop_loss_pct": 0.07,
        "trailing_activate_pct": 0.10,
        "trailing_drawdown_pct": 0.10,
        "max_holding_days": 60,
    },
    "brick_reversal_v1": {},
    "ma5_failure_v1": {"ma5_break_days": 2},
    "zg_swing_v1": SWING_EXIT_DEFAULTS,
    "zg_brick_v1": BRICK_EXIT_DEFAULTS,
    "zg_standard_v2": STANDARD_EXIT_V2_DEFAULTS,
    "zg_brick_ultrashort_v2": BRICK_ULTRASHORT_V2_DEFAULTS,
    "zg_3221_v1": EXIT_3221_DEFAULTS,
    "zg_brick_3221_ultrashort_v1": BRICK_3221_ULTRASHORT_DEFAULTS,
}


class _ExitRules:
    """Exit signals: condition tree plus the named exit profile."""

    def __init__(
        self,
        spec: StrategySpec,
        signal_frame: pd.DataFrame,
        bars: pd.DataFrame,
        params: Mapping[str, Any] | None = None,
        zg_frames: Mapping[str, pd.DataFrame] | None = None,
        brick_signals: pd.DataFrame | None = None,
    ) -> None:
        self._profile = spec.exit_profile
        self._params = dict(
            DEFAULT_EXIT_PARAMS.get(self._profile or "", {})
        )
        if params:
            self._params.update(params)

        exit_signal = evaluate_exit(spec, signal_frame)
        self._exit_flags: set[tuple[str, date]] = set()
        if exit_signal is not None:
            for ts_code, trade_date, value in zip(
                signal_frame["ts_code"],
                signal_frame["trade_date"],
                exit_signal.fillna(False).astype(bool),
            ):
                if value:
                    self._exit_flags.add((ts_code, trade_date))

        entry_signal = evaluate_entry(spec, signal_frame)
        self._entry_flags = {
            (ts_code, trade_date)
            for ts_code, trade_date, value in zip(
                signal_frame["ts_code"],
                signal_frame["trade_date"],
                entry_signal.fillna(False).astype(bool),
            )
            if value
        }

        self._brick_ref: str | None = None
        for factor_ref in spec.factors:
            from core.quant.factors.registry import resolve

            if resolve(factor_ref.name, factor_ref.version).name == "zg.brick":
                self._brick_ref = factor_ref.name
                break
        self._brick_flags: set[tuple[str, date]] = set()
        if self._brick_ref is not None:
            column = f"{self._brick_ref}.red_to_green"
            if column in signal_frame.columns:
                for ts_code, trade_date, value in zip(
                    signal_frame["ts_code"],
                    signal_frame["trade_date"],
                    signal_frame[column].fillna(False).astype(bool),
                ):
                    if value:
                        self._brick_flags.add((ts_code, trade_date))

        zg_profiles = {
            "zg_swing_v1",
            "zg_brick_v1",
            "zg_standard_v2",
            "zg_brick_ultrashort_v2",
            "zg_3221_v1",
            "zg_brick_3221_ultrashort_v1",
        }
        self._bars_by_code: dict[str, pd.DataFrame] = (
            {}
            if self._profile in zg_profiles
            else {
                code: frame.sort_values("trade_date").reset_index(drop=True)
                for code, frame in bars.groupby("ts_code", sort=False)
            }
        )
        self._ma_cache: dict[tuple[str, int], pd.Series] = {}
        self._peak: dict[str, float] = {}
        self._zg_rules = (
            ZGExitRules(
                self._profile,
                signal_frame,
                bars,
                self._params,
                prepared_frames=zg_frames,
                prepared_brick_signals=brick_signals,
                economic_close_field=(
                    "continuous_close"
                    if spec.execution.effective_exit_fill_at == "same_close"
                    else "close"
                ),
                entry_fill_at=spec.execution.effective_entry_fill_at,
                entry_signal_dates=self._entry_flags,
            )
            if self._profile in zg_profiles
            else None
        )

    def should_exit(
        self,
        ts_code: str,
        trade_date: date,
        position: Position,
        bar: pd.Series,
    ) -> str | ExitAction | None:
        if (ts_code, trade_date) in self._exit_flags:
            return "exit_condition"
        if self._zg_rules is not None:
            return self._zg_rules.should_exit(ts_code, trade_date, position, bar)
        if self._profile == "trend_risk_v1":
            return self._trend_risk(ts_code, trade_date, position, bar)
        if self._profile == "brick_reversal_v1":
            if (ts_code, trade_date) in self._brick_flags:
                return "brick_reversal"
            return None
        if self._profile == "ma5_failure_v1":
            return self._ma_failure(ts_code, trade_date, self._params["ma5_break_days"])
        return None

    # ------------------------------------------------------------------
    # profile rules
    # ------------------------------------------------------------------

    def _trend_risk(
        self,
        ts_code: str,
        trade_date: date,
        position: Position,
        bar: pd.Series,
    ) -> str | None:
        if (
            self._consecutive_below_ma(ts_code, trade_date, 20)
            >= int(self._params["ma20_break_days"])
        ):
            return "ma20_break"

        close = float(bar["close"])
        avg_cost = float(position.average_cost)
        if avg_cost > 0:
            if close <= avg_cost * (1.0 - float(self._params["stop_loss_pct"])):
                return "stop_loss"

            peak = self._peak.get(ts_code)
            if peak is None:
                if close >= avg_cost * (1.0 + float(self._params["trailing_activate_pct"])):
                    peak = close
            else:
                peak = max(peak, close)
            if peak is not None:
                self._peak[ts_code] = peak
                if close <= peak * (1.0 - float(self._params["trailing_drawdown_pct"])):
                    return "trailing_stop"

        if self._holding_days(ts_code, trade_date, position) >= int(
            self._params["max_holding_days"]
        ):
            return "max_holding"

        if bool(bar.get("is_st_approx", False)):
            return "st_approx"
        return None

    def _ma_failure(
        self, ts_code: str, trade_date: date, days: int
    ) -> str | None:
        if self._consecutive_below_ma(ts_code, trade_date, 5) >= days:
            return "ma5_failure"
        return None

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _frame_upto(self, ts_code: str, trade_date: date) -> pd.DataFrame:
        frame = self._bars_by_code.get(ts_code)
        if frame is None:
            return pd.DataFrame()
        return frame[frame["trade_date"] <= trade_date]

    def _ma_series(self, ts_code: str, period: int) -> pd.Series:
        key = (ts_code, period)
        cached = self._ma_cache.get(key)
        if cached is not None:
            return cached
        frame = self._bars_by_code.get(ts_code)
        if frame is None or frame.empty:
            series = pd.Series(dtype=float)
        else:
            series = frame["continuous_close"].rolling(period, min_periods=period).mean()
            series.index = frame["trade_date"]
        self._ma_cache[key] = series
        return series

    def _consecutive_below_ma(
        self, ts_code: str, trade_date: date, period: int
    ) -> int:
        frame = self._frame_upto(ts_code, trade_date)
        if frame.empty:
            return 0
        ma = self._ma_series(ts_code, period).reindex(frame["trade_date"])
        below = (frame["continuous_close"].to_numpy() < ma.to_numpy()).tolist()
        count = 0
        for flag in reversed(below):
            if flag:
                count += 1
            else:
                break
        return count

    def _holding_days(
        self, ts_code: str, trade_date: date, position: Position
    ) -> int:
        if position.last_buy_date is None:
            return 0
        frame = self._bars_by_code.get(ts_code)
        if frame is None or frame.empty:
            return 0
        days = frame[
            (frame["trade_date"] >= position.last_buy_date)
            & (frame["trade_date"] <= trade_date)
        ]
        return int(len(days))


class _SignalExecutor:
    """signal_provider implementation: entries by ranking, exits by rules."""

    def __init__(
        self,
        spec: StrategySpec,
        signal_frame: pd.DataFrame,
        exit_rules: _ExitRules,
        cost_model: CostModel,
        *,
        ignore_position_limit: bool = False,
        fixed_entry_notional: float | None = None,
        same_close_price_field: str = "continuous_close",
    ) -> None:
        self._spec = spec
        self._exit_rules = exit_rules
        self._max_positions = (
            spec.portfolio.max_positions if spec.portfolio is not None else 10
        )
        self._target_weight = (
            spec.portfolio.target_weight if spec.portfolio is not None else 0.1
        )
        if fixed_entry_notional is not None and fixed_entry_notional <= 0:
            raise ValueError("fixed_entry_notional must be positive")
        self._ignore_position_limit = ignore_position_limit
        self._fixed_entry_notional = fixed_entry_notional
        self._lot_size = cost_model.lot_size
        self._entry_fill_at = spec.execution.effective_entry_fill_at
        self._exit_fill_at = spec.execution.effective_exit_fill_at
        if same_close_price_field not in {"close", "continuous_close"}:
            raise ValueError(
                "same_close_price_field must be 'close' or 'continuous_close'"
            )
        if self._entry_fill_at == "same_close":
            self._entry_price_field = same_close_price_field
        elif self._entry_fill_at == "same_close_with_limit_fallback":
            self._entry_price_field = "close"
        else:
            self._entry_price_field = "open"
        self._exit_price_field = (
            "continuous_close" if self._exit_fill_at == "same_close" else "open"
        )
        self._valuation_field = (
            same_close_price_field
            if self._entry_fill_at == "same_close"
            else "close"
        )

        entry_signal = evaluate_entry(spec, signal_frame)
        work = signal_frame.assign(
            __entry__=entry_signal.fillna(False).astype(bool).to_numpy()
        )
        work = work[work["__entry__"]].drop(columns="__entry__")
        if spec.ranking is not None:
            field = spec.ranking.field
            ascending = spec.ranking.direction == "asc"
            work = work.sort_values(
                field, ascending=ascending, kind="stable", na_position="last"
            )
        rank_field = spec.ranking.field if spec.ranking is not None else None
        scores = (
            work[rank_field].astype(float).to_numpy()
            if rank_field is not None
            else [0.0] * len(work)
        )
        self._candidates: dict[date, list[tuple[str, float]]] = defaultdict(list)
        self._pending_exit_shares: dict[str, int] = {}
        for trade_date, ts_code, score in zip(
            work["trade_date"], work["ts_code"], scores
        ):
            self._candidates[trade_date].append(
                (ts_code, float(score) if not pd.isna(score) else float("nan"))
            )

    def __call__(
        self, trade_date: date, portfolio, market
    ) -> list[OrderRequest]:
        orders: list[OrderRequest] = []

        for ts_code, position in list(portfolio.positions.items()):
            if position.shares <= 0:
                self._pending_exit_shares.pop(ts_code, None)
                continue
            pending_shares = self._pending_exit_shares.get(ts_code)
            if pending_shares is not None:
                if pending_shares == position.shares:
                    continue
                self._pending_exit_shares.pop(ts_code, None)
            if position.locked_shares > 0:
                continue
            bar = market.bar(trade_date, ts_code)
            if bar is None:
                continue
            reason = self._exit_rules.should_exit(ts_code, trade_date, position, bar)
            if reason is not None:
                action = reason if isinstance(reason, ExitAction) else ExitAction(reason)
                raw_quantity = int(position.shares * action.fraction)
                quantity = (raw_quantity // self._lot_size) * self._lot_size
                if action.fraction >= 1.0:
                    quantity = position.shares
                elif quantity <= 0:
                    quantity = position.shares
                orders.append(
                    risk_exit_order(
                        Signal(
                            ts_code=ts_code,
                            signal_date=trade_date,
                            side=OrderSide.SELL,
                            score=0.0,
                            reason=action.reason,
                        ),
                        trade_date,
                        quantity,
                        price_field=self._exit_price_field,
                    )
                )
                self._pending_exit_shares[ts_code] = position.shares

        close_prices = market.close_prices(
            trade_date, self._valuation_field
        )
        equity = portfolio.equity(close_prices)
        held = sum(
            1
            for position in portfolio.positions.values()
            if position.total_shares > 0
        )
        for ts_code, score in self._candidates.get(trade_date, []):
            if not self._ignore_position_limit and held >= self._max_positions:
                break
            existing = portfolio.positions.get(ts_code)
            if existing is not None and existing.total_shares > 0:
                continue
            bar = market.bar(trade_date, ts_code)
            if bar is None or not bool(bar.get("is_entry_eligible", False)):
                continue
            price = float(bar[self._valuation_field])
            if self._fixed_entry_notional is None:
                quantity = shares_for_target(
                    equity,
                    self._target_weight,
                    price,
                    self._lot_size,
                )
            else:
                quantity = int(
                    self._fixed_entry_notional / price / self._lot_size
                ) * self._lot_size
            if quantity <= 0:
                continue
            price_field = self._entry_price_field
            if (
                self._entry_fill_at == "same_close_with_limit_fallback"
                and float(bar["close"])
                >= float(bar["up_limit"]) * (1.0 - 1e-9)
            ):
                price_field = "open"
            orders.append(
                entry_order(
                    Signal(
                        ts_code=ts_code,
                        signal_date=trade_date,
                        side=OrderSide.BUY,
                        score=score,
                        reason="entry",
                    ),
                    trade_date,
                    quantity,
                    price_field=price_field,
                )
            )
            held += 1

        return orders


@dataclass
class _RunState:
    status: str
    error: str | None = None


class QuantService:
    """Orchestrates the quant platform behind one stable entry point."""

    def __init__(
        self,
        settings: QuantSettings,
        repository=None,
        provider=None,
    ) -> None:
        self._settings = settings
        self._repository = repository
        self._provider = provider
        self._runs: dict[str, _RunState] = {}
        self._interrupted_marked = repository is not None

    # ------------------------------------------------------------------
    # data commands
    # ------------------------------------------------------------------

    def initialize_data(self) -> Mapping[str, object]:
        repository = self._ensure_repository()
        return {"ok": True, "db_path": str(self._settings.db_path)}

    def sync_data(
        self, start: date | None = None, end: date | None = None
    ) -> Mapping[str, object]:
        repository = self._ensure_repository()
        from core.quant.data.sync_service import DEFAULT_SYNC_START, SyncService
        from core.quant.data.tushare_provider import TushareProvider

        provider = self._provider or TushareProvider(
            token=self._settings.tushare_token,
            calls_per_minute=self._settings.calls_per_minute,
        )
        sync = SyncService(provider=provider, repository=repository)
        end = end or dt.date.today()
        if start is not None:
            sync.backfill(start, end)
        else:
            sync.sync_latest(end)
        return {"data_version": repository.data_version()}

    def sync_industry_data(
        self, src: str = "SW2021", level: str = "L1"
    ) -> Mapping[str, object]:
        repository = self._ensure_repository()
        from core.quant.data.sync_service import SyncService
        from core.quant.data.tushare_provider import TushareProvider

        provider = self._provider or TushareProvider(
            token=self._settings.tushare_token,
            calls_per_minute=self._settings.calls_per_minute,
        )
        result = SyncService(
            provider=provider, repository=repository
        ).sync_industry_metadata(src=src, level=level)
        return {**result, "status": "done"}

    def audit_data(self, start: date, end: date) -> Mapping[str, object]:
        repository = self._ensure_repository()
        try:
            bars = repository.load_standard_bars(start, end)
            blockers: list[str] = []
            bar_count = int(len(bars))
        except QuantError as error:
            bar_count = 0
            blockers = [str(error)]
        return {
            "data_version": repository.data_version(),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "bars": bar_count,
            "blockers": blockers,
        }

    def build_context(
        self, start: date, end: date, force: bool = False
    ) -> Mapping[str, object]:
        repository = self._ensure_repository()
        from core.quant.context.builder import ContextBuilder

        started = time.monotonic()
        result = ContextBuilder(repository).build(start, end, force=force)
        return {
            "data_signature": result.data_signature,
            "market_rows_written": result.market_rows_written,
            "industry_rows_written": result.industry_rows_written,
            "elapsed_seconds": time.monotonic() - started,
            "quality_warnings": list(result.quality_warnings),
        }

    def research_context(
        self,
        strategy_path: Path,
        start: date,
        end: date,
        output: Path,
        *,
        bootstrap_samples: int = 1000,
        seed: int = 7,
    ) -> Mapping[str, object]:
        repository = self._ensure_repository()
        from core.quant.research.context_study import run_context_study

        return run_context_study(
            repository,
            strategy_path=strategy_path,
            start=start,
            end=end,
            output=output,
            bootstrap_samples=bootstrap_samples,
            seed=seed,
            cache_dir=self._settings.db_path.parent / "factor_cache",
        )

    def data_status(self) -> Mapping[str, object]:
        repository = self._ensure_repository()
        return {
            "data_version": repository.data_version(),
            "db_path": str(self._settings.db_path),
            "has_token": self._settings.has_token,
        }

    # ------------------------------------------------------------------
    # backtests
    # ------------------------------------------------------------------

    def submit_backtest(
        self, strategy_path: Path, start: date, end: date
    ) -> str:
        repository = self._ensure_repository()
        run_id = repository.begin_run(
            {
                "kind": "backtest",
                "strategy_path": str(strategy_path),
                "start": start.isoformat(),
                "end": end.isoformat(),
            }
        )
        self._runs[run_id] = _RunState(status="queued")
        return run_id

    def execute_backtest(
        self, run_id: str, strategy_path: Path, start: date, end: date
    ) -> None:
        _reset_order_counter()
        self._runs[run_id] = _RunState(status="running")
        try:
            spec = load_strategy(strategy_path)
            if (
                spec.execution.effective_entry_fill_at.startswith("same_close")
                or spec.execution.effective_exit_fill_at == "same_close"
            ):
                raise ValueError(
                    "same_close 会让完整日线信号在同一收盘价成交，存在前视误差；"
                    "请改用 next_open"
                )
            repository = self._ensure_repository()
            warmup_start = _factor_warmup_start(repository, spec, start)
            factor_bars = repository.load_standard_bars(warmup_start, end)
            bars = factor_bars[factor_bars["trade_date"] >= start].copy()
            signal_frame = build_signal_frame(
                spec,
                factor_bars,
                cache_dir=self._settings.db_path.parent / "factor_cache",
            )

            initial_capital = (
                spec.portfolio.initial_capital
                if spec.portfolio is not None and spec.portfolio.initial_capital
                else DEFAULT_INITIAL_CAPITAL
            )
            cost_model = CostModel.load_defaults()
            exit_rules = _ExitRules(spec, signal_frame, factor_bars)
            executor = _SignalExecutor(spec, signal_frame, exit_rules, cost_model)
            valuation_field = (
                "continuous_close"
                if spec.execution.effective_entry_fill_at == "same_close"
                else "close"
            )
            engine = BacktestEngine(
                bars,
                initial_capital,
                cost_model,
                valuation_field=valuation_field,
                corporate_actions=CorporateActionBook(
                    repository.load_corporate_actions(start, end)
                ),
            )
            result = engine.run(executor)

            metrics = compute_metrics(
                result.equity_curve,
                result.fills,
                decisions=result.decisions,
                benchmark=self._benchmark_series(start, end),
                corporate_actions=result.corporate_actions,
            )
            self._persist_backtest(
                run_id, spec, result, metrics, cost_model, start, end
            )
            self._runs[run_id] = _RunState(status="done")
        except Exception as error:  # noqa: BLE001 - 失败状态必须可查询
            repository = self._repository
            if repository is not None:
                repository.finish_run(run_id, "failed", str(error))
            self._runs[run_id] = _RunState(status="failed", error=str(error))

    def _persist_backtest(
        self,
        run_id: str,
        spec: StrategySpec,
        result,
        metrics: Mapping[str, float],
        cost_model: CostModel,
        start: date,
        end: date,
    ) -> None:
        repository = self._ensure_repository()
        repository.save_trades(
            run_id,
            [
                {
                    "trade_id": fill.order_id,
                    "ts_code": fill.ts_code,
                    "side": fill.side.value,
                    "trade_date": fill.trade_date.isoformat(),
                    "quantity": fill.quantity,
                    "price": fill.price,
                    "commission": fill.commission,
                    "stamp_duty": fill.stamp_duty,
                    "transfer_fee": fill.transfer_fee,
                    "slippage": fill.slippage,
                    "reason": fill.reason,
                }
                for fill in result.fills
            ],
        )
        repository.save_equity(
            run_id,
            [
                {
                    "trade_date": row.trade_date.isoformat(),
                    "cash": row.cash,
                    "market_value": row.market_value,
                    "nav": row.equity,
                }
                for row in result.equity_curve.itertuples(index=False)
            ],
        )
        repository.save_metrics(run_id, dict(metrics))

        data_version = repository.data_version()
        report = build_report(
            run_id=run_id,
            strategy_id=spec.strategy_id,
            strategy_hash=run_identity(
                spec, data_version, ENGINE_VERSION, 0
            ),
            data_version=data_version,
            engine_version=ENGINE_VERSION,
            seed=0,
            cost_model=cost_model.to_dict(),
            metrics=metrics,
            reject_reasons=result.reject_counts,
            sample_start=start.isoformat(),
            sample_end=end.isoformat(),
            fill_at=spec.execution.fill_at,
            entry_fill_at=spec.execution.effective_entry_fill_at,
            exit_fill_at=spec.execution.effective_exit_fill_at,
        )
        payload = {
            **report,
            "trades": [
                {
                    "trade_id": fill.order_id,
                    "ts_code": fill.ts_code,
                    "side": fill.side.value,
                    "trade_date": fill.trade_date.isoformat(),
                    "quantity": fill.quantity,
                    "price": fill.price,
                    "reason": fill.reason,
                }
                for fill in result.fills
            ],
            "equity_curve": [
                {
                    "trade_date": row.trade_date.isoformat(),
                    "cash": row.cash,
                    "market_value": row.market_value,
                    "nav": row.equity,
                }
                for row in result.equity_curve.itertuples(index=False)
            ],
        }
        self._settings.runs_path.mkdir(parents=True, exist_ok=True)
        (self._settings.runs_path / f"{run_id}.json").write_text(
            to_json(payload), encoding="utf-8"
        )
        repository.finish_run(run_id, "done")

    # ------------------------------------------------------------------
    # stock optimization
    # ------------------------------------------------------------------

    def submit_stock_optimization(
        self, ts_code: str, search_path: Path, start: date, end: date
    ) -> str:
        repository = self._ensure_repository()
        run_id = repository.begin_run(
            {
                "kind": "stock_optimization",
                "ts_code": ts_code,
                "search_path": str(search_path),
                "start": start.isoformat(),
                "end": end.isoformat(),
            }
        )
        self._runs[run_id] = _RunState(status="queued")
        return run_id

    def execute_stock_optimization(
        self,
        run_id: str,
        ts_code: str,
        search_path: Path,
        start: date,
        end: date,
    ) -> None:
        self._runs[run_id] = _RunState(status="running")
        try:
            repository = self._ensure_repository()
            payload = json.loads(search_path.read_text(encoding="utf-8"))
            base_path = Path(payload["base_strategy"])
            if not base_path.is_absolute():
                base_path = search_path.parent / base_path
            param_space = payload["param_space"]
            base_spec = load_strategy(base_path)
            dates = repository.load_trade_dates(start, end)
            if not dates:
                raise QuantError("no trade dates in requested window")
            bars = repository.load_standard_bars(start, end, ts_codes=[ts_code])
            if bars.empty:
                raise QuantError(f"no bars for {ts_code} in window")
            cost_model = CostModel.load_defaults()

            def evaluate(params: Mapping[str, Any], date_index) -> Mapping[str, float]:
                spec, exit_params = _apply_params(base_spec, params)
                window = bars[bars["trade_date"].isin(set(date_index))]
                if window.empty or len(window) < 2:
                    return {
                        "trade_count": 0.0,
                        "calmar": 0.0,
                        "annualized_return": 0.0,
                        "win_rate_lower_bound": float("nan"),
                    }
                frame = build_signal_frame(spec, window)
                exit_rules = _ExitRules(spec, frame, window, params=exit_params)
                executor = _SignalExecutor(spec, frame, exit_rules, cost_model)
                engine = BacktestEngine(
                    window, DEFAULT_INITIAL_CAPITAL, cost_model
                )
                result = engine.run(executor)
                if len(result.equity_curve) < 2:
                    return {
                        "trade_count": 0.0,
                        "calmar": 0.0,
                        "annualized_return": 0.0,
                        "win_rate_lower_bound": float("nan"),
                    }
                return compute_metrics(
                    result.equity_curve,
                    result.fills,
                    corporate_actions=result.corporate_actions,
                )

            results = walk_forward_optimize(
                evaluate,
                param_space,
                pd.DatetimeIndex([pd.Timestamp(d) for d in dates]),
            )
            candidates = select_robust(results)
            payload_out = {
                "run_id": run_id,
                "ts_code": ts_code,
                "candidates": [
                    {
                        "rank": candidate.rank,
                        "params": candidate.params,
                        "selection_score": candidate.selection_score,
                        "test_score_mean": candidate.test_score_mean,
                        "stability": candidate.stability,
                        "total_trades": candidate.total_trades,
                        "evidence": candidate.evidence,
                    }
                    for candidate in candidates
                ],
            }
            self._settings.runs_path.mkdir(parents=True, exist_ok=True)
            (self._settings.runs_path / f"{run_id}.json").write_text(
                json.dumps(payload_out, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            repository.finish_run(run_id, "done")
            self._runs[run_id] = _RunState(status="done")
        except Exception as error:  # noqa: BLE001
            repository = self._repository
            if repository is not None:
                repository.finish_run(run_id, "failed", str(error))
            self._runs[run_id] = _RunState(status="failed", error=str(error))

    # ------------------------------------------------------------------
    # status and reports
    # ------------------------------------------------------------------

    def run_status(self, run_id: str) -> Mapping[str, object]:
        state = self._runs.get(run_id)
        if state is not None:
            return {
                "run_id": run_id,
                "status": state.status,
                "error": state.error,
            }
        record = self._store_record(run_id)
        if record is not None:
            return {"run_id": run_id, **record}
        return {"run_id": run_id, "status": "unknown"}

    def run_report(self, run_id: str) -> Mapping[str, object]:
        path = self._settings.runs_path / f"{run_id}.json"
        if not path.is_file():
            raise QuantError(f"report not found for run {run_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------

    def _ensure_repository(self):
        if self._repository is None:
            from core.quant.data.repository import QuantRepository

            repository = QuantRepository(self._settings.db_path)
            repository.initialize()
            self._repository = repository
            self._mark_interrupted_runs()
        return self._repository

    def _mark_interrupted_runs(self) -> None:
        """Persist interrupted runs so a restart never reports success."""
        if self._interrupted_marked:
            return
        self._interrupted_marked = True
        connection = getattr(self._repository, "connection", None)
        if connection is None:
            return
        try:
            connection.execute(
                "UPDATE backtest_run SET status = 'interrupted', "
                "error = 'service restarted mid-run' WHERE status = 'running'"
            )
        except Exception:  # noqa: BLE001 - 恢复标记失败不影响主流程
            pass

    def _store_record(self, run_id: str) -> dict[str, str] | None:
        repository = self._repository
        if repository is None:
            return None
        connection = getattr(repository, "connection", None)
        if connection is not None:
            try:
                row = connection.execute(
                    "SELECT status, error FROM backtest_run WHERE run_id = ?",
                    [run_id],
                ).fetchone()
            except Exception:  # noqa: BLE001
                return None
            if row is None:
                return None
            return {"status": row[0] or "unknown", "error": row[1]}
        store = getattr(repository, "store", None)
        if store is not None and hasattr(store, "runs"):
            record = store.runs.get(run_id)
            if record is not None:
                return {
                    "status": getattr(record, "status", "unknown"),
                    "error": getattr(record, "error", None),
                }
        return None

    def _benchmark_series(self, start: date, end: date) -> pd.Series | None:
        repository = self._repository
        connection = getattr(repository, "connection", None)
        if connection is None:
            return None
        try:
            frame = connection.execute(
                "SELECT trade_date, close FROM raw_index_daily "
                "WHERE ts_code = '000300.SH' AND trade_date >= ? AND trade_date <= ? "
                "ORDER BY trade_date",
                [start, end],
            ).df()
        except Exception:  # noqa: BLE001 - 基准缺失不阻断回测
            return None
        if frame.empty:
            return None
        return pd.Series(
            frame["close"].to_numpy(), index=pd.to_datetime(frame["trade_date"])
        )


def _factor_warmup_start(
    repository, spec: StrategySpec, start: date
) -> date:
    """Return the earliest prior session needed by declared factors."""
    from core.quant.factors.registry import resolve

    sessions = max(
        (
            resolve(ref.name, ref.version).min_lookback
            for ref in spec.factors
        ),
        default=0,
    )
    if sessions <= 0:
        return start
    if not hasattr(repository, "load_trade_dates"):
        return start
    search_start = start - dt.timedelta(days=max(730, sessions * 4))
    prior_dates = repository.load_trade_dates(
        search_start, start - dt.timedelta(days=1)
    )
    if not prior_dates:
        return start
    return prior_dates[-sessions] if len(prior_dates) >= sessions else prior_dates[0]


def _reset_order_counter() -> None:
    """Reset the process-global order counter before each run.

    Q4's ``events.next_order_id`` keeps a module-level counter, which breaks
    the reproducibility contract (identical runs must produce identical
    trade ids). The integration layer resets it at run start; the first
    version executes runs serially so no two runs interleave.
    """
    from core.quant.engine import events

    events._ORDER_COUNTER["value"] = 0


def _apply_params(
    spec: StrategySpec, params: Mapping[str, Any]
) -> tuple[StrategySpec, dict[str, Any]]:
    """Split override params into factor params and exit-profile params."""
    data = spec.model_dump()
    exit_params: dict[str, Any] = {}
    factor_params: dict[str, dict[str, Any]] = defaultdict(dict)
    for key, value in params.items():
        if key.startswith("exit."):
            exit_params[key[len("exit.") :]] = value
            continue
        marker = ".params."
        position = key.find(marker)
        if position < 0:
            raise QuantError(
                f"param key {key!r} must be '<factor>.params.<name>' or 'exit.<name>'"
            )
        factor_name = key[:position]
        param_name = key[position + len(marker) :]
        factor_params[factor_name][param_name] = value

    for factor_ref in data["factors"]:
        overrides = factor_params.get(factor_ref["name"])
        if overrides:
            factor_ref["params"].update(overrides)
    return StrategySpec.model_validate(data), exit_params
