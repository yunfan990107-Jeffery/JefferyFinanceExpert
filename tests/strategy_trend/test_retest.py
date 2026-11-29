import pytest

from core.strategy_trend.retest import Quote, find_retest, replay_anchors


def quote(low, close, high=None, *, eligible=True, st=False):
    return Quote(low, close, close+1 if high is None else high, eligible, st)


def test_first_retest_then_strictly_later_confirmation():
    quotes = {0: quote(99,102), 1: quote(102,103), 3: quote(99,100,102),
              4: quote(100,102,103), 5: quote(101,103,104)}
    hold = find_retest(quotes, 0, 100., 15, 'hold')
    confirmed = find_retest(quotes, 0, 100., 15, 'confirm')
    assert (hold.status,hold.touch,hold.decision) == ('ready',3,3)
    assert (confirmed.status,confirmed.touch,confirmed.decision) == ('ready',3,5)
    assert find_retest(quotes, 0, 100., 4, 'confirm').status == 'unresolved'


@pytest.mark.parametrize('broken', [quote(98.99,102),quote(99,99.99),quote(100,102,st=True)])
def test_disqualified_retest_does_not_restart(broken):
    quotes = {1: broken, 2: quote(100,101,102), 3: quote(100,103)}
    assert find_retest(quotes,0,100.,15,'confirm').status in {'support_break','st'}


def test_suspension_consumes_time_and_cannot_turn_into_confirmation():
    q = {8: quote(101,102,103), 10: quote(100,101,102), 14: quote(101,103)}
    assert find_retest(q,0,100.,15,'confirm').status == 'no_reconfirm'
    assert find_retest({11: q[10]},0,100.,15,'hold').status == 'no_touch'


@pytest.mark.parametrize('bad,expected', [(quote(101,106),'extended'),(quote(101,104,eligible=False),'ineligible')])
def test_first_confirmation_is_not_replaced_by_later_cheaper_bar(bad,expected):
    q = {1: quote(100,101,102), 2: bad, 3: quote(100,103)}
    assert find_retest(q,0,100.,15,'confirm').status == expected


def test_no_overlap_and_rejected_entry_does_not_block_future_day():
    q = {1: quote(103,104), 2: quote(100,101,102), 3: quote(102,103),
         5: quote(100,102), 8: quote(101,102), 9: quote(101,103),10: quote(100,101)}

    def event(i):
        return dict(status='rejected' if i==2 else 'closed', entry_date=None if i==2 else i+1,
                    exit_index=None if i==2 else i+4)

    rows = list(replay_anchors(q, [(i,100.) for i in (0,1,3,6,9)], 25, 'hold', event))
    assert [r.status for r in rows] == ['rejected','watch_skip','closed','position_skip','closed']
