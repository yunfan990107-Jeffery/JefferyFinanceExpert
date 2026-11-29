"""Independent saved-ledger audit with an explicit capacity, no strategy imports.

Versioned separately because the original ten-position audit is SHA-bound by
prior evidence. This extends its cash/entitlement accounting, not trading rules.
"""
from bisect import bisect_left
from pathlib import Path

import numpy as np
import pandas as pd

from core.strategy_three.calendar_audit import read


def audit_account(folder, calendar, *, max_positions, initial=1_000_000.):
    folder = Path(folder)
    nav, fills, holdings, rights, orders, decisions = [read(folder, n) for n in
        ('nav', 'fills', 'holdings', 'rights', 'orders', 'decisions')]
    assert list(nav.trade_date) == list(calendar), 'calendar gap'
    assert nav.positions.max() <= max_positions, 'capacity exceeded'
    assert nav.cash.min() >= -1e-7, 'negative cash'
    assert (orders.signal_date < orders.target_date).all(), 'decision after execution'
    order_map = orders.set_index('order_id').to_dict('index')
    by_day = {d: g.to_dict('records') for d, g in fills.groupby('trade_date')}
    held = {d: g.set_index('ts_code').to_dict('index') for d, g in holdings.groupby('trade_date')}
    indices = {d: i for i, d in enumerate(calendar)}
    n = len(calendar)
    cash_accrued, cash_paid = np.zeros(n), np.zeros(n)
    earned, accrued, listed = {}, {}, {}
    for right in rights.to_dict('records'):
        record = indices[right['record_date']]
        ex = max(record + 1, bisect_left(calendar, right['ex_date']))
        pay = max(ex, bisect_left(calendar, right['pay_date']))
        listing = max(ex, bisect_left(calendar, right['list_date']))
        if ex < n:
            cash_accrued[ex] += right['cash_amount']
        if pay < n:
            cash_paid[pay] += right['cash_amount']
        item = right['ts_code'], right['stock_shares']
        for mapping, i in ((earned, record), (accrued, ex), (listed, listing)):
            mapping.setdefault(i, []).append(item)
        assert held[right['record_date']][right['ts_code']]['shares'] == right['base_shares'], 'record base'
    cash, receivable, shares, pending, future, last_buy = initial, 0., {}, {}, {}, {}
    cash_errors, equity_errors = [], []
    for i, day in enumerate(calendar):
        receivable += cash_accrued[i] - cash_paid[i]
        cash += cash_paid[i]
        for code, q in accrued.get(i, []):
            pending[code] = pending.get(code, 0) + q
            future[code] = future.get(code, 0) - q
        for code, q in listed.get(i, []):
            pending[code] -= q
            shares[code] = shares.get(code, 0) + q
        for fill in by_day.get(day, []):
            order = order_map[fill['order_id']]
            assert order['signal_date'] == fill['signal_date'] < day
            assert day >= order['target_date'] and fill['quantity'] > 0
            code, q = fill['ts_code'], fill['quantity']
            fees = fill['commission'] + fill['stamp_duty'] + fill['transfer_fee']
            if fill['side'] == 'buy':
                assert shares.get(code, 0) + pending.get(code, 0) + future.get(code, 0) == 0, 'unexpected add'
                assert q % 100 == 0, 'buy lot'
                cash -= fill['price'] * q + fees
                shares[code] = shares.get(code, 0) + q
                last_buy[code] = day
            else:
                assert last_buy[code] < day, 'T+1'
                assert q <= shares.get(code, 0), 'oversell'
                assert q % 100 == 0 or q == shares[code], 'partial odd lot'
                cash += fill['price'] * q - fees
                shares[code] -= q
            assert cash >= -1e-7, 'negative actual cash'
        for code, q in earned.get(i, []):
            future[code] = future.get(code, 0) + q
        expected = {c for c in shares.keys() | pending.keys() | future.keys()
                    if shares.get(c, 0) + pending.get(c, 0) + future.get(c, 0) > 0}
        actual, value = held.get(day, {}), 0.
        assert set(actual) == expected, 'economic holdings'
        for code, row in actual.items():
            assert row['shares'] == shares.get(code, 0), 'shares'
            assert row['pending_shares'] == pending.get(code, 0), 'pending shares'
            assert row['unaccrued_stock'] == future.get(code, 0), 'future shares'
            value += (row['shares'] + row['pending_shares']) * row['price']
        row = nav.iloc[i]
        cash_errors.append(abs(row.cash - cash))
        equity_errors.append(abs(row.equity - cash - receivable - value))
        assert cash_errors[-1] < 1e-5, 'cash ledger'
        assert abs(row.cash_receivable - receivable) < 1e-5, 'receivable'
        assert abs(row.market_value - value) < 1e-5, 'market value'
        assert equity_errors[-1] < 1e-5, 'equity ledger'
        assert row.positions == len(expected), 'position count'
    assert len(fills) == int(decisions.status.eq('filled').sum()), 'fill coverage'
    for oid, group in fills.groupby('order_id'):
        assert group.quantity.sum() <= order_map[oid]['quantity'], 'order enlarged'
    cycles = pd.concat([read(folder, 'closed'), read(folder, 'open')], ignore_index=True)
    for cycle in cycles.to_dict('records'):
        end = cycle['exit_date'] if cycle['status'] == 'closed' else calendar[-1]
        part = fills.loc[fills.ts_code.eq(cycle['ts_code']) & fills.trade_date.ge(cycle['entry_date']) & fills.trade_date.le(end)]
        buys, sells = part.loc[part.side.eq('buy')], part.loc[part.side.eq('sell')]
        assert len(buys) == 1
        fee = lambda f: f.commission + f.stamp_duty + f.transfer_fee
        debit, proceeds = float((buys.price * buys.quantity + fee(buys)).sum()), float((sells.price * sells.quantity - fee(sells)).sum())
        dividend = float(rights.loc[rights.ts_code.eq(cycle['ts_code']) & rights.record_date.ge(cycle['entry_date']) & rights.record_date.le(end), 'cash_amount'].sum()) if not rights.empty else 0.
        assert abs(debit - cycle['debit']) < 1e-5 and abs(proceeds - cycle['proceeds']) < 1e-5
        assert abs(dividend - cycle['cash_dividends']) < 1e-5
        assert abs((proceeds + dividend + cycle['mark']) / debit - 1 - cycle['net_return']) < 1e-10
    return dict(days=n, fills=len(fills), cycles=len(cycles), rights=len(rights),
                cash_max_error=max(cash_errors), equity_max_error=max(equity_errors))
