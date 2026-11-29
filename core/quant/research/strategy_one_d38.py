"""Correction replay of all original D35 thresholds using D37 account workflow."""
import json
from pathlib import Path
import numpy as np
import pandas as pd

from core.quant.research import strategy_one_d37 as replay
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.entry_aligned_exit import EntryAlignedExitRules
from core.quant.research.holding_state_exit import FEATURES, observe
from core.quant.strategy.zg_exit import ExitAction

OUTPUT = Path('research/backtests/2026-10-10-d38-legacy-ridge-correction')
THRESHOLDS = {'aligned_ridge05': -.005, 'aligned_ridge10': -.01, 'aligned_ridge20': -.02}


def ridge_prediction(model, vector):
    return float(((vector - np.array(model['mean'])) / np.array(model['scale']))
                 @ np.array(model['coef']) + model['intercept'])


class RidgeCorrectionRules(EntryAlignedExitRules):
    def should_exit(self, code, day, position, bar):
        # These modes have no D37 action: the parent supplies corrected causal state
        # and the unchanged original stop/time rules, without a model trade.
        original = super().should_exit(code, day, position, bar)
        if original or day.year < 2021:
            return original
        state = self.states[code]
        close = float(bar['continuous_close'])
        v = observe(self.states, code, position.last_buy_date, int(bar['ordinal']), close, state['anchor'])
        v.update(distance5=close / float(bar['ma5']) - 1, distance20=close / float(bar['ma20']) - 1,
                 volatility=-float(bar['low_volatility']), momentum=float(bar['momentum_change']))
        vector = np.array([v[c] for c in FEATURES])
        model = self.models['ridge'].get(day.year)
        if model and np.isfinite(vector).all() and ridge_prediction(model, vector) < THRESHOLDS[self.mode]:
            action = ExitAction('holding_state')
            self.requests.append(dict(ts_code=code, entry_date=position.last_buy_date,
                trade_date=day, reason=action.reason, fraction=1., shares=position.shares, **v))
            return action
        return None


def run():
    previous = replay.OUTPUT, replay.MODES, replay.EntryAlignedExitRules
    try:
        replay.OUTPUT = OUTPUT
        replay.MODES = ['top3_baseline', *THRESHOLDS]
        replay.EntryAlignedExitRules = RidgeCorrectionRules
        replay.run()
    finally:
        replay.OUTPUT, replay.MODES, replay.EntryAlignedExitRules = previous
    summary = pd.read_csv(OUTPUT / 'comparison.csv').set_index('candidate_id')
    old = pd.read_csv(replay.OUTPUT / 'comparison.csv').set_index('candidate_id').loc['aligned_ridge1']
    fields = ['annualized_return', 'max_drawdown', 'sharpe', 'closed_event_count', 'event_win_rate', 'average_event_return']
    parity = {c: abs(old[c] - summary.loc['aligned_ridge10', c]) < 1e-8 for c in fields}
    checks = {mode: r.execution_check(OUTPUT / mode, row.closed_event_count) for mode, row in summary.iterrows()}
    if not all(parity.values()) or not all(checks.values()):
        raise ValueError('legacy correction parity/ledger failure')
    r._write_json(OUTPUT / 'correction_review.json', dict(mid_threshold_d37_parity=parity, execution_checks=checks,
        original_thresholds=THRESHOLDS, note='Correction of original trials, not new optimized thresholds.'))
    manifest = json.loads((OUTPUT / 'manifest.json').read_text(encoding='utf-8'))
    manifest['code_hashes'][Path(__file__).name] = r._sha256(Path(__file__))
    manifest['input_hashes']['d37_comparison'] = r._sha256(replay.OUTPUT / 'comparison.csv')
    manifest['output_hashes'] = {str(p.relative_to(OUTPUT)): r._sha256(p) for p in OUTPUT.rglob('*')
                                 if p.is_file() and p.name != 'manifest.json'}
    r._write_json(OUTPUT / 'manifest.json', manifest)


if __name__ == '__main__':
    run()
