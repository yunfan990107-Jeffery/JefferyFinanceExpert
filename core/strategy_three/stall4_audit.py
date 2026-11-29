"""Actual-cost event arithmetic, independent of the exit rule and fee model."""
from datetime import date, timedelta

import numpy as np
import pandas as pd

from core.quant.engine.costs import CostModel


def day(value):
    return pd.Timestamp(value).date()


def audit_actual_event(event, bp, quotes):
    assert bp in (10, 20)
    ledger, rights = list(event['ledger']), list(event['rights'])
    if event['status'] == 'rejected':
        assert not ledger and event['entry_quantity'] == 0
        return
    assert ledger and ledger[0]['side'] == 'buy' and len(ledger) == event['n_fills']
    assert sum(f['side'] == 'buy' for f in ledger) == 1
    entry, initial = day(ledger[0]['trade_date']), int(ledger[0]['quantity'])
    assert entry == day(event['entry_date']) and initial == event['entry_quantity']
    listed = lambda r, d: max(day(r['ex_date']), day(r['list_date']), day(r['record_date']) + timedelta(days=1)) <= d
    for right in rights:
        record = day(right['record_date'])
        base = initial + sum(int(r['stock']) for r in rights if day(r['record_date']) < record and listed(r, record))
        base -= sum(int(f['quantity']) for f in ledger if f['side'] == 'sell' and day(f['trade_date']) <= record)
        assert base == right['base_shares'] > 0
    debit, proceeds, sold, previous = 0., 0., 0, entry
    capacity_fraction = CostModel.load_defaults().max_volume_participation
    for fill in ledger:
        trade, decision, quantity = day(fill['trade_date']), day(fill['signal_date']), int(fill['quantity'])
        assert decision < trade and trade >= previous and quantity > 0
        previous = trade
        bar = quotes[trade]
        raw = float(bar['open'])
        assert abs(raw - fill['raw_price']) < 1e-9 and bar['is_tradable'] and not bar['is_suspended']
        assert quantity <= int(float(bar['volume_shares']) * capacity_fraction // 100) * 100
        buy = fill['side'] == 'buy'
        price = round(raw * (1 + bp / 10000 * (1 if buy else -1)), 4)
        value = price * quantity
        commission = round(max(5., .00025 * value), 2)
        transfer = round((.00002 if trade < date(2022, 4, 29) else .00001) * value, 2)
        stamp = round((.001 if trade < date(2023, 8, 28) else .0005) * value if not buy else 0., 2)
        assert abs(fill['price'] - price) < 1e-10
        assert abs(fill['commission'] - commission) < 1e-8
        assert abs(fill['transfer_fee'] - transfer) < 1e-8 and abs(fill['stamp_duty'] - stamp) < 1e-8
        if buy:
            assert quantity % 100 == 0 and raw < float(bar['up_limit']) * (1 - 1e-9)
            debit += value + commission + transfer + stamp
        else:
            available = initial + sum(int(r['stock']) for r in rights if listed(r, trade)) - sold
            assert trade > entry and quantity <= available
            assert quantity % 100 == 0 or quantity == available
            assert raw > float(bar['down_limit']) * (1 + 1e-9)
            sold += quantity
            proceeds += value - commission - transfer - stamp
    remaining = initial + sum(int(r['stock']) for r in rights) - sold
    cash = sum(float(r['cash']) for r in rights)
    assert remaining == event['remaining_shares'] >= 0
    assert abs(cash - event['cash_dividends']) < 1e-8 and abs(debit - event['buy_debit_10']) < 1e-8
    if event['status'] == 'closed':
        assert remaining == 0 and day(event['exit_date']) == day(ledger[-1]['trade_date'])
        assert abs((proceeds + cash) / debit - 1 - event['return_10']) < 1e-10
    else:
        assert event['status'].startswith('open') and pd.isna(event['return_10'])
    # The field name is inherited; its value uses this run's actual bp.
    last = quotes[max(quotes)]['close'] if remaining else 0.
    assert np.isclose((proceeds + cash + remaining * last) / debit - 1, event['mark_return_10'], rtol=0, atol=1e-10)
