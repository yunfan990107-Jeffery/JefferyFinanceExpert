"""Isolate partial profits from the old hard-stop bundle; six registered tests."""
from core.strategy_three.exit_rules import ExitRule, Decision
from core.strategy_three.replay_kernel_v2 import ReplayKernel


POLICIES = {f'{protection}_{method}': dict(horizon=60, protection=protection, method=method)
            for method in ('flight60', '3221_60') for protection in ('pure', 'yellow', 's1')}


class ProfitRule(ExitRule):
    def __init__(self, policy, *, signal_low, cost_cont):
        if policy not in POLICIES:
            raise ValueError('unregistered isolated profit policy')
        self.spec = POLICIES[policy]
        super().__init__(self.spec['method'], signal_low=signal_low, cost_cont=cost_cont)

    def on_close(self, bar, held):
        if held >= self.spec['horizon']:
            return Decision('time_limit')
        if bar is None:
            return None
        close = float(bar['continuous_close'])
        if self.spec['protection'] == 'yellow' and close < float(bar['yellow_line']):
            return Decision('yellow_break')
        if self.spec['protection'] == 's1' and bool(bar['exit_s1']):
            return Decision('s1')
        gain = close / self.cost_cont - 1.
        if self.spec['method'] == 'flight60':
            if self.stage >= 1:
                self.bbi_below = self.bbi_below + 1 if close < float(bar['exit_bbi']) else 0
                return Decision('bbi_trail') if self.bbi_below >= 2 else None
            if gain + 1e-12 >= .05 and close > float(bar['exit_bbi']) and held >= 2 and bool(bar['exit_two_bulls']):
                return Decision('flight_half', .5, 1)
        else:
            stage = sum(gain + 1e-12 >= level for level in (.20, .35, .51875))
            if stage > self.stage:
                return Decision(f'3221_stage_{stage}', (1., .7, .5, .3)[stage], stage)
        return None


class ProfitReplay(ReplayKernel):
    policies = POLICIES
    rule_factory = ProfitRule
