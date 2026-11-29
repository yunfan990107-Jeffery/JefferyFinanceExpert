"""Trusted strategy plugins reusing frozen formulas and execution engines.

No network/LLM, source DB writes, user Python evaluation or paper journal appends.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Protocol

import pandas as pd

from core.quant.data.repository import QuantRepository
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.engine.costs import CostModel
from core.quant.service import _ExitRules, _SignalExecutor, _factor_warmup_start, _reset_order_counter
from core.quant.strategy.evaluator import build_signal_frame, evaluate_entry
from core.quant.strategy.loader import parse_strategy
from .data import validate_sessions, save_inputs, decision_history
from .reporting import account_report
from .storage import clean, sha_file
from .registry import ROOT


class StrategyPlugin(Protocol):
    def prepare(self, settings, start, end, folder, progress, *, purpose='backtest'): ...
    def backtest_frames(self, history, actions, start, end, *, ranked=None, stock=None): ...


def candidate_rows(ranked, quotes, *, ascending=False):
    """Stable ranks are calculated before any client-side display filters."""
    work = ranked.loc[ranked.entry_hit.fillna(False)].copy()
    work = work.merge(quotes[['ts_code','close','pre_close','is_entry_eligible','is_tradable']],
                      on='ts_code', how='left', validate='one_to_one')
    work = work.loc[work.is_entry_eligible.fillna(False) & work.is_tradable.fillna(False)]
    work = work.sort_values(['rank_score','ts_code'], ascending=[ascending,True], na_position='last', kind='stable')
    work['rank'] = range(1, len(work)+1)
    work['change_pct'] = (work.close / work.pre_close - 1) * 100
    return clean(work.to_dict('records'))


def prepare_declarative_frame(spec, history, day):
    frame = build_signal_frame(spec, history.loc[history.trade_date.le(day)])
    frame['entry_hit'] = evaluate_entry(spec, frame).fillna(False).astype(bool)
    field = spec.ranking.field if spec.ranking else 'entry_score'
    frame['rank_score'] = frame[field] if field in frame else 0.
    return frame.loc[frame.trade_date.eq(day)].copy()


class DeclarativePlugin:
    def __init__(self, definition):
        self.definition = definition
        self.spec = parse_strategy(definition['spec'])

    def signals(self, history, day):
        return prepare_declarative_frame(self.spec, history, day)

    def prepare(self, settings, start, end, folder, progress, *, purpose='backtest'):
        progress('checking_data', '检查交易日与完整数据分区')
        repo = QuantRepository(settings.db_path, read_only=True)
        try:
            validate_sessions(repo, start, end)
            progress('loading_data', '读取主板历史行情，仅使用结束日及以前数据')
            history = repo.load_standard_bars(_factor_warmup_start(repo,self.spec,start), end, repo.mainboard_security_codes())
            actions = repo.load_corporate_actions(start,end)
            version = repo.data_version()
        finally:
            repo.close()
        if history.empty:
            raise ValueError('行情横截面为空，不能视为没有信号')
        progress('computing_signals', '计算注册因子与条件树')
        ranked = self.signals(history,end)
        snapshot = decision_history(history,ranked,end) if purpose=='screen' else history
        hashes = save_inputs(folder, history=snapshot, actions=actions, ranked=ranked)
        return history, actions, ranked, dict(data_version=version,input_hashes=hashes,market_allowed=True,
            snapshot_scope='decision_features_and_candidate_charts_not_full_raw_history' if purpose=='screen' else 'engine_inputs',
            market_reason='该模板没有额外大盘开仓门槛；不代表市场安全')

    def backtest_frames(self, history, actions, start, end, *, ranked=None, stock=None):
        _reset_order_counter()
        history = history.loc[history.trade_date.le(end)].copy()
        if stock:
            history = history.loc[history.ts_code.eq(stock)].copy()
        if history.empty:
            raise ValueError('没有所选股票的行情')
        signals = build_signal_frame(self.spec,history)
        costs = replace(CostModel.load_defaults(),slippage_rate=.002)
        executor = _SignalExecutor(self.spec,signals,_ExitRules(self.spec,signals,history),costs)
        result = BacktestEngine(history.loc[history.trade_date.ge(start)],
            self.spec.portfolio.initial_capital or 1e6,costs,valuation_field='close',
            corporate_actions=CorporateActionBook(actions)).run(executor)
        return account_report(self.definition,result,costs,start,end)


class StrategyOnePlugin:
    def __init__(self, definition):
        self.definition = definition

    def verify_frozen(self):
        for relative, expected in self.definition['frozen_config']['runtime_hashes'].items():
            path = ROOT / relative
            if not path.is_file() or sha_file(path) != expected:
                raise ValueError(f'冻结代码漂移，停止运行：{relative}')

    def rank_candidates(self, candidates, history):
        from core.quant.research.strategy_one_d19 import apply_market_variant
        from core.quant.research.strategy_one_d21 import apply_ranking_variant, build_rank_state
        gated = apply_market_variant(candidates,'union_low_mid_5slot')
        return apply_ranking_variant(gated,build_rank_state(history,gated[['ts_code','trade_date']]),'ma_depth_20')

    def prepare(self, settings, start, end, folder, progress, *, purpose='backtest'):
        from core.quant.research.strategy_one_d23 import strategy_for_d23_variant
        from core.quant.research.strategy_one_d21 import _d21_warmup_start
        from core.quant.research.strategy_one_forward import build_forward_cash_panels
        from core.quant.research.cash_breadth_reversal_backtest import build_candidate_frame
        from core.quant.research.strategy_one_d19 import _prepare_candidates
        from core.quant.research.strategy_one_d31_rules import build_technical_state
        self.verify_frozen()
        if start < date(2016,1,4):
            raise ValueError('冻结策略一支持2016-01-04起的研究区间')
        progress('checking_data','检查冻结实现、完整数据分区和市场上下文')
        repo = QuantRepository(settings.db_path,read_only=True)
        try:
            dates = validate_sessions(repo,start,end)
            context_start = start-timedelta(days=60)
            market = repo.load_market_states(context_start,end,'market.v1')
            market.trade_date = pd.to_datetime(market.trade_date).dt.date
            if not set(dates).issubset(set(market.trade_date)) or len(market.loc[market.trade_date.lt(dates[0])])<5:
                raise ValueError('市场宽度上下文不完整，不能解释为禁止开仓或没有信号')
            if market.trade_date.duplicated().any():
                raise ValueError('市场横截面日期重复')
            spec = strategy_for_d23_variant('recent_cohort_any_loss_cap5')
            origin = _d21_warmup_start(repo,spec,date(2016,1,4))
            progress('loading_data','读取冻结起点历史，保持指标计算起点不变')
            history = repo.load_standard_bars(origin,end,repo.mainboard_security_codes())
            actions = repo.load_corporate_actions(start,end)
            progress('computing_signals','计算双上五v1与无收益标签的现金价值横截面')
            signal = build_signal_frame(spec,history)
            panels = Path(folder)/'cash_panels'
            build_forward_cash_panels(repo,context_start,end,panels)
            candidates = build_candidate_frame(repo,settings.db_path,signal,panels,context_start,end)
            # Lag-5 breadth is built on the full prior market calendar, not only
            # dates that happened to have a stock/signal.
            candidates = candidates.loc[candidates.trade_date.ge(start)].copy()
            gated_input = _prepare_candidates(candidates,market)
            progress('ranking','应用冻结市场门槛及80/20横截面排序')
            ranked = self.rank_candidates(gated_input,history)
            technical = build_technical_state(history)
            history = history.merge(technical,on=['ts_code','trade_date'],validate='one_to_one')
            history['ind_ma'] = history.ma_cross
            version = repo.data_version()
        finally:
            repo.close()
        if ranked.empty:
            raise ValueError('股票日横截面为空，不是已证实的零信号')
        snapshot = decision_history(history,ranked,end) if purpose=='screen' else history
        hashes = save_inputs(folder,history=snapshot,actions=actions,ranked=ranked,market=market)
        today = market.loc[market.trade_date.eq(dates[-1])].iloc[0]
        prior = market.loc[market.trade_date.le(dates[-1])].iloc[-6]
        gates=self.definition['frozen_config']['market_gates']
        a = today.above_ma60_ratio <= gates['ma60_low'] and today.above_ma20_ratio > prior.above_ma20_ratio
        b = today.advancer_ratio >= gates['advancer'] and today.above_ma60_ratio <= gates['ma60_mid']
        return history,actions,ranked,dict(data_version=version,input_hashes=hashes,market_allowed=bool(a or b),
            snapshot_scope='decision_features_and_candidate_charts_not_full_raw_history' if purpose=='screen' else 'engine_inputs',
            market_reason='低位宽度修复' if a else '中低位上涨强扩散' if b else '不满足冻结市场开仓门槛，今日不新增买入',
            market_values=clean(today.to_dict()))

    def backtest_frames(self, history, actions, start, end, *, ranked=None, stock=None):
        from core.quant.research.strategy_one_d23 import strategy_for_d23_variant
        from core.quant.research.strategy_one_d48 import build_provider as d23_provider
        from core.quant.research.strategy_one_d51 import build_provider as ma_provider
        from core.quant.research.execution_budget import BudgetAuditEngine
        from core.quant.research.scaling_catalog import ScalingEngine
        self.verify_frozen()
        _reset_order_counter()
        bars = history.loc[history.trade_date.between(start,end)].copy()
        ranked = ranked.loc[ranked.trade_date.between(start,end)].copy()
        strong = set(ranked.loc[ranked.strong_only_day,'trade_date'])
        if stock:
            # Preserve full-market percentile ranks; constrain entries only.
            ranked['entry_hit'] &= ranked.ts_code.eq(stock)
        prepared = (strategy_for_d23_variant('recent_cohort_any_loss_cap5'),bars,ranked,None,strong)
        costs = replace(CostModel.load_defaults(),slippage_rate=.002)
        if self.definition['mode'] == 'D23':
            provider,_ = d23_provider(prepared,'baseline',costs)
            engine = BudgetAuditEngine(bars,1e6,costs,valuation_field='close',
                corporate_actions=CorporateActionBook(actions),cancelled=set())
        else:
            provider,_ = ma_provider(prepared,'ma_cross',costs)
            engine = ScalingEngine(bars,1e6,costs,valuation_field='close',
                corporate_actions=CorporateActionBook(actions),cancelled=set(),observer=provider)
        return account_report(self.definition,engine.run(provider),costs,start,end)


def get_plugin(definition):
    plugins = {'declarative':DeclarativePlugin, 'strategy_one':StrategyOnePlugin}
    try:
        return plugins[definition['plugin']](definition)
    except KeyError as error:
        raise ValueError('未注册的策略插件') from error
