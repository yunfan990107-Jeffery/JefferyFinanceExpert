"""One causal failure gate over the frozen pure-flight exit, no entry changes."""
import numpy as np
import pandas as pd

from core.strategy_three.exit_rules import Decision
from core.strategy_three.profit_rules import ProfitRule
from core.strategy_three.replay_kernel_v2 import ReplayKernel


POLICIES = ('pure_flight60', 'stall4_flight60')


class Stall4Rule(ProfitRule):
    def __init__(self, policy, *, signal_low, cost_cont):
        if policy not in POLICIES:
            raise ValueError('unregistered stall4 policy')
        self.stall_enabled = policy == 'stall4_flight60'
        super().__init__('pure_flight60', signal_low=signal_low, cost_cont=cost_cont)

    def on_close(self, bar, held):
        if self.stall_enabled and held < 60:
            if bar is not None:
                gain = float(bar['continuous_close']) / self.cost_cont - 1.
                if np.isfinite(gain):
                    self.peak_gain = max(self.peak_gain, gain)
            if held >= 4 and self.peak_gain + 1e-12 < .03:
                return Decision('failed_to_escape')
        return super().on_close(bar, held)


class Stall4Replay(ReplayKernel):
    policies = {p: dict(horizon=60) for p in POLICIES}
    rule_factory = Stall4Rule


def select_operational(events, indices, calendar_length):
    selected = []
    for _, stock in events.groupby('ts_code', sort=True):
        busy = -1
        for index, row in stock.sort_values('signal_date').iterrows():
            if indices[row.signal_date] < busy:
                continue
            selected.append(index)
            if pd.notna(row.entry_date):
                busy = int(row.exit_index) if pd.notna(row.exit_index) else calendar_length
    return events.loc[selected].copy()
