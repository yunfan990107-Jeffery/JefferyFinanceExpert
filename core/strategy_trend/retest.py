"""Causal price retest state machine; all decisions are made at observed closes."""
from dataclasses import dataclass
import math


TOUCH_DAYS = 10
CONFIRM_DAYS = 3
MODES = ('hold','confirm')


@dataclass(frozen=True, slots=True)
class Quote:
    low: float
    close: float
    high: float
    eligible: bool
    st: bool


@dataclass(frozen=True, slots=True)
class Outcome:
    status: str
    touch: int | None
    decision: int


@dataclass(frozen=True, slots=True)
class Replay:
    status: str
    outcome: Outcome | None = None
    event: dict | None = None


def find_retest(quotes, origin, pivot, last, mode):
    if mode not in MODES or not math.isfinite(pivot) or pivot <= 0:
        raise ValueError('unknown mode or invalid breakout level')
    touch = None
    touch_high = None
    deadline = origin+TOUCH_DAYS
    day = origin+1
    while day <= min(deadline,last):
        q = quotes.get(day)
        if q is not None:
            if q.st:
                return Outcome('st',touch,day)
            if q.low < .99*pivot or q.close < pivot:
                return Outcome('support_break',touch,day)
            first_touch = touch is None and q.low <= 1.01*pivot
            if first_touch:
                touch, touch_high = day,q.high
                if mode=='confirm':
                    deadline = day+CONFIRM_DAYS
            if (first_touch and mode=='hold') or (mode=='confirm' and touch is not None and day>touch and q.close>touch_high):
                reason = 'ineligible' if not q.eligible else 'extended' if q.close>1.05*pivot else 'ready'
                return Outcome(reason,touch,day)
        day += 1
    if last < deadline:
        return Outcome('unresolved',touch,last)
    return Outcome('no_touch' if touch is None else 'no_reconfirm',touch,deadline)


def replay_anchors(quotes, anchors, last, mode, event_at_close):
    """One active watch/position at a time; each anchor receives a disposition."""
    available, watch_through = -1,-1
    for origin,pivot in anchors:
        if origin < available:
            yield Replay('watch_skip' if origin <= watch_through else 'position_skip')
            continue
        path = find_retest(quotes,origin,pivot,last,mode)
        if path.status != 'ready':
            available = path.decision
            watch_through = path.decision-1
            yield Replay(path.status,path)
            continue
        event = event_at_close(path.decision)
        watch_through = path.decision
        if event['entry_date'] is None:
            available = path.decision+1
        else:
            available = event['exit_index'] if event['exit_index'] is not None else last+1
        yield Replay(event['status'],path,event)
