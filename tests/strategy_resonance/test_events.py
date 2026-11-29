from importlib import import_module

import pandas as pd


def replay_frame():
    days = list(pd.bdate_range('2020-01-02', periods=28).date)
    f = pd.DataFrame({'ts_code': '000001.SZ', 'trade_date': days,
        'open': 10., 'high': 11., 'low': 9., 'close': 10., 'pre_close': 10.,
        'volume_shares': 1_000_000., 'amount_yuan': 10_000_000., 'adj_factor': 1.,
        'continuous_open': 10., 'continuous_high': 11., 'continuous_low': 9., 'continuous_close': 10.,
        'up_limit': 11., 'down_limit': 9., 'is_st_approx': False, 'is_suspended': False,
        'is_tradable': True, 'is_entry_eligible': True, 'limit_status': 'normal'})
    return days, f


def test_signal_cannot_fill_at_same_close_and_static_d23_costs():
    days, f = replay_frame()
    event = import_module('core.strategy_resonance.events').D23EventReplay(f, days, bp=20).event(days[0])
    assert event['entry_date'] == days[1]
    assert event['fills'][0]['price'] == 10.02
    assert event['entry_quantity'] == 10_000
    assert event['exit_signal_date'] == days[20]
    assert event['exit_date'] == days[21]
    assert event['status'] == 'closed'


def test_stop_uses_fee_inclusive_cost_and_executes_later_open():
    days, f = replay_frame()
    f.loc[2, ['close', 'continuous_close']] = 9.2
    f.loc[3, ['open', 'continuous_open']] = 9.1
    event = import_module('core.strategy_resonance.events').D23EventReplay(f, days, bp=10).event(days[0])
    assert event['exit_signal_date'] == days[2] and event['exit_date'] == days[3]
    assert event['exit_reason'] == 'stop_loss'
    assert event['net_return'] < -.07


def test_twenty_clock_follows_frozen_quote_count_not_market_gap():
    days, f = replay_frame()
    f = f.drop(index=[8, 9, 10]).reset_index(drop=True)
    event = import_module('core.strategy_resonance.events').D23EventReplay(f, days, bp=10).event(days[0])
    assert event['exit_signal_date'] == days[23]
    assert event['exit_date'] == days[24]


def test_holding_dedup_does_not_turn_each_label_into_its_own_queue():
    days, f = replay_frame()
    candidates = f.loc[[0, 2, 22], ['ts_code', 'trade_date']]
    rows, dispositions = import_module('core.strategy_resonance.events').stock_queue(f, candidates, days, bp=10)
    assert len(rows) == 2
    assert [d['disposition'] for d in dispositions] == ['attempted', 'held_skip', 'attempted']


def test_entry_at_limit_is_rejected_and_does_not_lock_following_signal():
    days, f = replay_frame()
    f.loc[1, 'open'] = 11.
    candidates = f.loc[[0, 2], ['ts_code', 'trade_date']]
    rows, dispositions = import_module('core.strategy_resonance.events').stock_queue(f, candidates, days, bp=10)
    assert rows[0]['status'] == 'rejected'
    assert rows[1]['entry_date'] == days[3]
    assert len(dispositions) == 2
