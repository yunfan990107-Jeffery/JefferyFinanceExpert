"""All original D36 stages with real-entry feature initialization."""
import numpy as np
from core.quant.research.entry_aligned_exit import seed_episode, advance_peak
from core.quant.research.holding_state_exit import FEATURES, observe
from core.quant.research.staged_exit import predict_tree, stage_exit_reason
from core.quant.research.strategy_one_optimization import _StrategyOneExitRules
from core.quant.strategy.zg_exit import ExitAction


class CorrectedStagedExitRules(_StrategyOneExitRules):
    def __init__(self, *args, models, mode, **kwargs):
        super().__init__(*args, **kwargs)
        self.models, self.mode = models, mode.removeprefix('aligned_')
        self.states, self.samples, self.requests = {}, [], []
        self.observation_count = self.alignment_failures = 0

    def should_exit(self, code, day, position, bar):
        extended = self.mode in {'extend', 'extend_trend', 'combined'} and day.year >= 2021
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
        v.update(distance5=close/float(bar['ma5'])-1, distance20=close/float(bar['ma20'])-1,
                 volatility=-float(bar['low_volatility']), momentum=float(bar['momentum_change']))
        actual_age = self._holding_days(code, day, position)
        self.observation_count += 1
        if actual_age != v['age']:
            self.alignment_failures += 1
            raise ValueError('holding age mismatch')
        if len(self.samples) < 200:
            self.samples.append(dict(ts_code=code, entry_date=position.last_buy_date, trade_date=day,
                actual_age=actual_age, anchor=state['anchor'], peak=state['peak'], **v))
        vector = np.array([[v[c] for c in FEATURES]])
        if not np.isfinite(vector).all():
            return None
        remaining, future = self.models['remaining'].get(day.year), self.models['forward'].get(day.year)
        before = predict_tree(remaining, vector)[0] if remaining else np.nan
        after = predict_tree(future, vector)[0] if future else np.nan
        reason = stage_exit_reason(v['age'], self.mode, before, after, close, float(bar['ma20']), float(bar['ma5']))
        if reason:
            self.requests.append(dict(ts_code=code, entry_date=position.last_buy_date, trade_date=day,
                reason=reason, fraction=1., shares=position.shares, **v))
            return ExitAction(reason)
        return None
