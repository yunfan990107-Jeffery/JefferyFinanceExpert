from datetime import date, datetime

import pandas as pd
import pytest

from core.paper_trading.account import PaperJournal, account_view, select_session
from core.paper_trading.execution import replay


def stamp(day, clock='18:30'):
    return datetime.fromisoformat(f'2026-11-{day:02d}T{clock}:00+08:00')


def payload(day=9, nav=101000):
    return dict(signal_date=f'2026-11-{day:02d}', next_open=f'2026-11-{day+1:02d}T09:30:00+08:00',
                input_hashes={'one': 'abc'}, status='complete', signals=[], orders=[], fills=[], positions=[],
                nav=nav, cash=100000, market_value=1000, cash_receivable=0, decisions=[])


def test_new_account_and_read_only_view(tmp_path):
    journal = PaperJournal(tmp_path)
    journal.initialize(now=stamp(7))
    view = account_view(journal)
    assert view['nav'] == view['cash'] == 100000
    assert view['latest_session'] is None and view['curve'] == []
    assert view['strategy'] == 'D23' and not view['live_orders']


def test_append_is_idempotent_and_keeps_original(tmp_path):
    journal = PaperJournal(tmp_path)
    journal.initialize(now=stamp(7))
    assert journal.commit(payload(), now=stamp(9))
    assert not journal.commit(payload(), now=stamp(9))
    with pytest.raises(ValueError, match='changed'):
        journal.commit(payload(nav=102000), now=stamp(9))
    view = account_view(journal)
    assert view['nav'] == 101000 and len(view['curve']) == 1
    assert view['daily_return'] == pytest.approx(.01)


def test_reject_historical_incomplete_and_late_records(tmp_path):
    journal = PaperJournal(tmp_path)
    journal.initialize(now=stamp(7))
    with pytest.raises(ValueError, match='outside'):
        journal.commit(payload(6), now=stamp(7))
    with pytest.raises(ValueError, match='outside'):
        journal.commit(payload(), now=stamp(10,'09:30'))
    with pytest.raises(ValueError, match='incomplete'):
        journal.commit(dict(payload(), input_hashes={}), now=stamp(9))
    assert not account_view(journal)['curve']


def test_calendar_skips_weekend_and_refuses_missing_session():
    calendar = [date(2026,11,d) for d in (6,9,10,11,12)]
    assert select_session(calendar, stamp(7), stamp(7), None) is None
    assert select_session(calendar, stamp(9), stamp(7), None) == tuple(calendar[1:3])
    assert select_session(calendar, stamp(10,'09:00'), stamp(7), None) == tuple(calendar[1:3])
    with pytest.raises(ValueError, match='missed'):
        select_session(calendar, stamp(11), stamp(7), date(2026,11,9))


def test_account_cannot_silently_skip_its_first_session():
    calendar = [date(2026,11,d) for d in (6,9,10,11,12)]
    with pytest.raises(ValueError, match='missed'):
        select_session(calendar, stamp(10), stamp(7), None)


def test_real_d23_replay_uses_100k_and_never_fills_at_signal_close():
    first, second = date(2026, 11, 9), date(2026, 11, 10)
    bars = pd.DataFrame([
        dict(ts_code='600000.SH', trade_date=day, open=10, high=11, low=9, close=10,
             pre_close=10, volume_shares=1e7, amount_yuan=1e8, adj_factor=1,
             continuous_close=10, continuous_open=10, continuous_high=11, continuous_low=9,
             up_limit=11, down_limit=9, is_suspended=False, is_tradable=True,
             is_entry_eligible=True, is_st_approx=False, limit_status='') for day in (first, second)
    ])
    ranked = pd.DataFrame([dict(ts_code='600000.SH', trade_date=first, entry_hit=True, rank_score=1.)])
    prefix = replay(bars.iloc[:1], ranked, set(), pd.DataFrame())
    actual = replay(bars, ranked, set(), pd.DataFrame())
    assert actual[first] == prefix[first]
    assert actual[first]['nav'] == 100000 and not actual[first]['fills']
    assert actual[first]['orders'][0]['quantity'] == 1000
    assert actual[second]['fills'][0]['signal_date'] == str(first)
    assert actual[second]['positions'][0]['market_value'] == 10000
    assert actual[second]['nav'] < 100000  # fees and slippage are not free
