"""Thin portfolio adapter for the byte-frozen B1-12 v1 entry definition."""
from core.quant.contracts import OrderSide
from core.strategy_three.calendar_account import CalendarAccount
from core.strategy_three.exit_rules import ExitRule
from core.strategy_three.strict12_baseline import verify_baseline


class Strict12Account(CalendarAccount):
    def __init__(self, calendar, entry_mode, exit_policy, **kwargs):
        verify_baseline()
        if entry_mode not in ('strict12', 'weekly_risk') or exit_policy not in ('fixed20', 'pure_flight60'):
            raise ValueError('unregistered fixed-baseline account')
        self.entry_mode, self.exit_policy = entry_mode, exit_policy
        super().__init__(calendar, 'strict_four' if entry_mode == 'strict12' else 'weekly', **kwargs)

    def _order(self, code, day, side, quantity, reason):
        if side == OrderSide.BUY:
            reason = 'strict12_proxy' if self.entry_mode == 'strict12' else 'weekly_risk'
        return super()._order(code, day, side, quantity, reason)

    def _buy_open(self, day, bars):
        before = {code: cycle.cycle_id for code, cycle in self.cycles.items()}
        super()._buy_open(day, bars)
        if self.exit_policy == 'fixed20':
            for code, cycle in self.cycles.items():
                if before.get(code) != cycle.cycle_id:
                    cycle.rule = ExitRule('fixed20', signal_low=0., cost_cont=cycle.rule.cost_cont)

    def step(self, day, bars):
        if (bars.strict12_proxy & ~bars.c12_risk).any():
            raise ValueError('frozen strict12 signal inconsistent with c12 risk condition')
        # Reuse tested mechanics only. Neither alias retains the old cash-value
        # screen nor the old four-condition entry; caller data is not mutated.
        view = bars.assign(cash_hit=bars.c12_risk, strict_four=bars.strict12_proxy)
        return super().step(day, view)
