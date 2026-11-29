"""D37 research exits: seed from the real fill day, never first T+1 callback."""
import numpy as np
import pandas as pd

from core.quant.research.holding_state_exit import FEATURES, observe
from core.quant.research.staged_exit import predict_tree, stage_exit_reason
from core.quant.research.strategy_one_optimization import _StrategyOneExitRules
from core.quant.strategy.zg_exit import ExitAction


def seed_episode(states, code, entry_date, day, history):
    dates = pd.to_datetime(history.trade_date)
    causal = history.loc[dates.ge(pd.Timestamp(entry_date)) & dates.le(pd.Timestamp(day))]
    entry = causal.loc[pd.to_datetime(causal.trade_date).eq(pd.Timestamp(entry_date))]
    if len(entry) != 1:
        raise ValueError('actual entry bar missing or duplicated')
    first = entry.iloc[0]
    anchor = float(first.open * first.continuous_close / first.close)
    peak = float(causal.continuous_close.max())
    if not np.isfinite([anchor, peak]).all() or min(anchor, peak) <= 0:
        raise ValueError('invalid entry anchor or peak')
    states[code] = dict(entry_date=entry_date, ordinal=int(first.ordinal), last_ordinal=int(causal.ordinal.max()),
                        anchor=anchor, peak=peak, half_requested=False)


def advance_peak(state, history, ordinal):
    previous = state['last_ordinal']
    if ordinal < previous:
        raise ValueError('holding observation moved backwards')
    if ordinal > previous + 1:
        missed = history.loc[history.ordinal.gt(previous) & history.ordinal.le(ordinal)]
        state['peak'] = max(state['peak'], float(missed.continuous_close.max()))
    state['last_ordinal'] = ordinal


def decide(mode, v, prediction, half_requested):
    age = v['age']
    weak = v['current_return'] <= 0 and v['distance5'] < 0 and v['momentum'] <= 0
    early_model = 2 <= age <= 4 and prediction < -.01
    if mode == 'model_start' and early_model:
        return ExitAction('startup_model')
    if mode in {'confirmed_start', 'combined'} and early_model and weak:
        return ExitAction('startup_confirmed')
    if mode == 'persistent_failure' and 4 <= age <= 10 and v['peak_return'] < .03 and weak:
        return ExitAction('startup_stalled')
    profit_risk = (age >= 5 and v['peak_return'] >= .08 and v['current_return'] > 0
                   and v['drawdown'] <= -.05 and v['distance5'] < 0 and v['momentum'] < 0)
    if mode == 'profit_full' and profit_risk:
        return ExitAction('profit_full')
    if mode in {'profit_half', 'combined'} and profit_risk and not half_requested:
        return ExitAction('profit_half', .5)
    return None


class EntryAlignedExitRules(_StrategyOneExitRules):
    def __init__(self, *args, models, mode, **kwargs):
        super().__init__(*args, **kwargs)
        self.models, self.mode, self.states = models, mode, {}
        self.samples, self.requests = [], []
        self.observation_count = 0
        self.alignment_failures = 0

    def should_exit(self, code, day, position, bar):
        extended = self.mode == 'aligned_extend_trend' and day.year >= 2021
        self._params['max_holding_days'] = 40 if extended else 20
        original = super().should_exit(code, day, position, bar)
        if original or day.year < 2021:
            return original
        state = self.states.get(code)
        if state is None or state['entry_date'] != position.last_buy_date:
            seed_episode(self.states, code, position.last_buy_date, day, self._bars_by_code[code])
            state = self.states[code]
        close = float(bar['continuous_close'])
        advance_peak(state, self._bars_by_code[code], int(bar['ordinal']))
        v = observe(self.states, code, position.last_buy_date, int(bar['ordinal']), close, state['anchor'])
        v.update(distance5=close / float(bar['ma5']) - 1,
                 distance20=close / float(bar['ma20']) - 1,
                 volatility=-float(bar['low_volatility']), momentum=float(bar['momentum_change']))
        actual_age = self._holding_days(code, day, position)
        self.observation_count += 1
        if actual_age != v['age']:
            self.alignment_failures += 1
            raise ValueError('model holding age differs from actual position clock')
        if len(self.samples) < 200:
            self.samples.append(dict(ts_code=code, entry_date=position.last_buy_date,
                trade_date=day, actual_age=actual_age, anchor=state['anchor'], peak=state['peak'], **v))
        vector = np.array([[v[c] for c in FEATURES]])
        if not np.isfinite(vector).all():
            return None
        remaining = self.models['remaining'].get(day.year)
        before = predict_tree(remaining, vector)[0] if remaining else np.nan
        if self.mode == 'aligned_ridge1':
            model = self.models['ridge'].get(day.year)
            prediction = float(((vector[0] - np.array(model['mean'])) / np.array(model['scale']))
                @ np.array(model['coef']) + model['intercept']) if model else np.nan
            action = ExitAction('holding_state') if prediction < -.01 else None
        elif self.mode in {'aligned_early5', 'aligned_extend_trend'}:
            future = self.models['forward'].get(day.year)
            after = predict_tree(future, vector)[0] if future else np.nan
            reason = stage_exit_reason(v['age'], self.mode.removeprefix('aligned_'), before, after,
                                       close, float(bar['ma20']), float(bar['ma5']))
            action = ExitAction(reason) if reason else None
        else:
            action = decide(self.mode, v, before, state['half_requested'])
        if action:
            if action.fraction < 1:
                state['half_requested'] = True
            self.requests.append(dict(ts_code=code, entry_date=position.last_buy_date,
                trade_date=day, reason=action.reason, fraction=action.fraction, shares=position.shares, **v))
        return action
