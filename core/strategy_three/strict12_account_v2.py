"""Cancel unsent sub-lot partial intents, matching the frozen event kernel.

The original adapter stays byte-frozen so failed capacity-v1 remains auditable.
"""
from core.strategy_three.strict12_account import Strict12Account


class Strict12AccountV2(Strict12Account):
    def _sell_open(self, day, bars):
        lot = self.schedule.base.lot_size
        for cycle in self.cycles.values():
            pending = cycle.pending
            if (pending is not None and pending.quantity == 0 and not pending.had_fill
                    and pending.action.target_remaining > 0
                    and self._needed(cycle, pending.action.target_remaining) < lot):
                cycle.pending = None
        return super()._sell_open(day, bars)
