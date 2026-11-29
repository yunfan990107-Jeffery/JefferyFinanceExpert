"""Only observable state enters these registered exit decisions."""
from dataclasses import dataclass
import math

CORE = ('cost5', 'break5', 'giveback25', 'atr25')
INDUSTRY = ('industry5', 'extend25')


@dataclass(frozen=True)
class State:
    age: int
    gain: float
    close: float
    ma5: float
    prior_min: float
    relative: float | None
    peak: float
    unit_cost: float
    atr: float


def decide(mode, s, *, extended=False, handled=False):
    if mode in ('cost5', 'break5', 'industry5') and s.age == 5 and s.gain <= 0:
        if (mode == 'cost5' or (mode == 'break5' and s.close < s.prior_min)
                or (mode == 'industry5' and s.relative is not None and s.relative <= -.02)):
            return 'early'
    if mode == 'extend25':
        if extended and (s.age >= 25 or s.close < s.ma5):
            return 'trail'
        if (s.age == 20 and not extended and s.gain >= .05 and s.close > s.ma5
                and s.relative is not None and s.relative > 0):
            return 'extend'
    if mode in ('giveback25', 'atr25') and not handled and 2 <= s.age < 20:
        if s.unit_cost > 0 and s.peak >= 1.05*s.unit_cost and s.close < s.ma5:
            retreat = s.peak-s.close
            if (mode == 'giveback25' and retreat >= .5*(s.peak-s.unit_cost)) or (
                    mode == 'atr25' and math.isfinite(s.atr) and s.atr > 0 and retreat > 2*s.atr):
                return 'trim'
    return None
