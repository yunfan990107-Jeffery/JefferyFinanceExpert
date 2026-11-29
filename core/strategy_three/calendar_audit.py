"""Independent cash/share reconstruction, without importing the account adapter."""
import argparse
from bisect import bisect_left
from datetime import date
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from core.strategy_two.inputs import ROOT, sha256_file, _write_json


def read(folder, name):
    frame = pd.read_parquet(folder / f'{name}.parquet')
    for col in ('trade_date', 'signal_date', 'target_date', 'record_date', 'ex_date',
                'pay_date', 'list_date', 'entry_date', 'exit_date'):
        if col in frame:
            frame[col] = pd.to_datetime(frame[col]).dt.date
    return frame


def audit_account(folder, calendar, initial=1_000_000.):
    folder = Path(folder)
    nav, fills, holdings, rights, orders, decisions = [read(folder, n) for n in
        ('nav', 'fills', 'holdings', 'rights', 'orders', 'decisions')]
    assert list(nav.trade_date) == list(calendar), 'calendar gap'
    assert nav.cash.min() >= -1e-7 and nav.positions.max() <= 10
    assert (orders.signal_date < orders.target_date).all(), 'decision after execution'
    by_id = orders.set_index('order_id').to_dict('index')
    n, indices = len(calendar), {d: i for i, d in enumerate(calendar)}
    fills_by_day = {d: g.to_dict('records') for d, g in fills.groupby('trade_date')}
    holding_days = {d: g.set_index('ts_code').to_dict('index') for d, g in holdings.groupby('trade_date')}
    accrued_cash, paid_cash = np.zeros(n), np.zeros(n)
    stock_accrued, stock_listed, stock_earned = {}, {}, {}
    for right in rights.to_dict('records'):
        record_i = indices[right['record_date']]
        ex_i = max(record_i + 1, bisect_left(calendar, right['ex_date']))
        pay_i = max(ex_i, bisect_left(calendar, right['pay_date']))
        list_i = max(ex_i, bisect_left(calendar, right['list_date']))
        if ex_i < n:
            accrued_cash[ex_i] += right['cash_amount']
        if pay_i < n:
            paid_cash[pay_i] += right['cash_amount']
        code, amount = right['ts_code'], right['stock_shares']
        stock_earned.setdefault(record_i, []).append((code, amount))
        stock_accrued.setdefault(ex_i, []).append((code, amount))
        stock_listed.setdefault(list_i, []).append((code, amount))
        got = holding_days.get(right['record_date'], {}).get(code, {}).get('shares', 0)
        assert got == right['base_shares'], 'record-date base shares'
    cash, receivable, shares, pending, future, last_buy = initial, 0., {}, {}, {}, {}
    cash_errors, equity_errors = [], []
    for i, day in enumerate(calendar):
        receivable += accrued_cash[i] - paid_cash[i]
        cash += paid_cash[i]
        for code, q in stock_accrued.get(i, []):
            pending[code] = pending.get(code, 0) + q
            future[code] = future.get(code, 0) - q
        for code, q in stock_listed.get(i, []):
            pending[code] -= q
            shares[code] = shares.get(code, 0) + q
        for f in fills_by_day.get(day, []):
            order = by_id[f['order_id']]
            assert order['signal_date'] == f['signal_date'] < day
            assert day >= order['target_date'] and f['quantity'] > 0
            code, q = f['ts_code'], f['quantity']
            fees = f['commission'] + f['stamp_duty'] + f['transfer_fee']
            if f['side'] == 'buy':
                assert shares.get(code, 0) + pending.get(code, 0) + future.get(code, 0) == 0, 'unexpected add'
                assert q % 100 == 0
                shares[code] = shares.get(code, 0) + q
                cash -= f['price'] * q + fees
                last_buy[code] = day
            else:
                assert last_buy[code] < day, 'T+1 violated'
                assert q <= shares.get(code, 0), 'oversell'
                assert q % 100 == 0 or q == shares[code], 'partial odd lot'
                shares[code] -= q
                cash += f['price'] * q - fees
            assert cash >= -1e-7, 'negative actual cash'
        for code, q in stock_earned.get(i, []):
            future[code] = future.get(code, 0) + q
        expected = {c for c in shares.keys() | pending.keys() | future.keys()
                    if shares.get(c, 0) + pending.get(c, 0) + future.get(c, 0) > 0}
        actual = holding_days.get(day, {})
        assert set(actual) == expected, 'missing economic holdings'
        value = 0.
        for code, h in actual.items():
            assert h['shares'] == shares.get(code, 0), 'share ledger'
            assert h['pending_shares'] == pending.get(code, 0), 'pending stock ledger'
            assert h['unaccrued_stock'] == future.get(code, 0), 'unaccrued stock ledger'
            value += (h['shares'] + h['pending_shares']) * h['price']
        recorded = nav.iloc[i]
        cash_errors.append(abs(recorded.cash - cash))
        equity_errors.append(abs(recorded.equity - (cash + receivable + value)))
        assert abs(recorded.cash - cash) < 1e-5, 'cash ledger'
        assert abs(recorded.cash_receivable - receivable) < 1e-5, 'receivable ledger'
        assert abs(recorded.market_value - value) < 1e-5, 'market-value ledger'
        assert abs(recorded.equity - cash - receivable - value) < 1e-5, 'equity ledger'
        assert recorded.positions == len(expected)
    assert len(fills) == int(decisions.status.eq('filled').sum()), 'fill decision coverage'
    for oid, group in fills.groupby('order_id'):
        assert group.quantity.sum() <= by_id[oid]['quantity'], 'old order enlarged'
    all_cycles = pd.concat([read(folder, 'closed'), read(folder, 'open')], ignore_index=True)
    for cycle in all_cycles.to_dict('records'):
        end = cycle['exit_date'] if cycle['status'] == 'closed' else calendar[-1]
        part = fills.loc[(fills.ts_code == cycle['ts_code']) &
            (fills.trade_date >= cycle['entry_date']) & (fills.trade_date <= end)]
        buys, sells = part.loc[part.side == 'buy'], part.loc[part.side == 'sell']
        assert len(buys) == 1
        fees = lambda f: f.commission + f.stamp_duty + f.transfer_fee
        debit = float((buys.price * buys.quantity + fees(buys)).sum())
        proceeds = float((sells.price * sells.quantity - fees(sells)).sum())
        dividends = 0. if rights.empty else float(rights.loc[(rights.ts_code == cycle['ts_code']) &
            (rights.record_date >= cycle['entry_date']) & (rights.record_date <= end), 'cash_amount'].sum())
        assert abs(debit - cycle['debit']) < 1e-5
        assert abs(proceeds - cycle['proceeds']) < 1e-5
        assert abs(dividends - cycle['cash_dividends']) < 1e-5
        assert abs((proceeds + dividends + cycle['mark']) / debit - 1 - cycle['net_return']) < 1e-10
    return dict(days=n, fills=len(fills), rights=len(rights), cycles=len(all_cycles),
        cash_max_error=max(cash_errors), equity_max_error=max(equity_errors))


def run(output):
    output = Path(output).resolve()
    manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['status'] == 'complete'
    for name, digest in manifest['source_identities'].items():
        assert sha256_file(Path(name)) == digest, name
    for name, digest in manifest['artifacts'].items():
        assert sha256_file(output / name) == digest, name
    paths = [str(output / p['path']) for p in manifest['input_parts']]
    con = duckdb.connect()
    con.read_parquet(paths).create_view('quotes')
    calendar = [d.date() if hasattr(d, 'date') else d for (d,) in con.execute('SELECT DISTINCT trade_date FROM quotes ORDER BY trade_date').fetchall()]
    assert con.execute('SELECT count(*) FROM quotes').fetchone()[0] == 7_570_683
    reports = {}
    for name in manifest['accounts']:
        folder = output / name
        reports[name] = audit_account(folder, calendar)
        holdings, fills, orders = [read(folder, n) for n in ('holdings', 'fills', 'orders')]
        con.register('h', holdings)
        mismatch = con.execute('''SELECT count(*) FROM h ASOF LEFT JOIN
            (SELECT * FROM quotes WHERE close>0) q
            ON h.ts_code=q.ts_code AND h.trade_date>=q.trade_date
            WHERE q.close IS NULL OR abs(h.price-q.close)>1e-8''').fetchone()[0]
        assert mismatch == 0, 'valuation quote mismatch'
        con.register('o', orders)
        invalid = con.execute('''SELECT count(*) FROM o LEFT JOIN quotes q
            ON o.ts_code=q.ts_code AND o.signal_date=q.trade_date WHERE o.side='buy'
            AND (q.ts_code IS NULL OR NOT q.cash_hit OR NOT q.is_entry_eligible
            OR NOT q.is_tradable OR (o.reason='strict_four' AND NOT q.strict_four)
            OR (o.reason='strict_plus_v2' AND NOT (q.strict_four AND q.legacy_v2)))''').fetchone()[0]
        assert invalid == 0, 'entry predicate mismatch'
        con.register('f', fills)
        priced = con.execute('''SELECT f.*,q.open raw_open FROM f JOIN quotes q
            ON f.ts_code=q.ts_code AND f.trade_date=q.trade_date''').fetchdf()
        assert len(priced) == len(fills)
        bp = int(name.rsplit('_', 1)[1])
        for f in priced.to_dict('records'):
            day = f['trade_date'].date()
            price = round(f['raw_open'] * (1 + bp / 10000 * (1 if f['side'] == 'buy' else -1)), 4)
            notional = price * f['quantity']
            stamp = .001 if day < date(2023, 8, 28) else .0005
            transfer = .00002 if day < date(2022, 4, 29) else .00001
            assert f['price'] == price
            assert abs(f['commission'] - round(max(5., .00025 * notional), 2)) < 1e-8
            assert abs(f['transfer_fee'] - round(transfer * notional, 2)) < 1e-8
            assert abs(f['stamp_duty'] - round(stamp * notional if f['side'] == 'sell' else 0., 2)) < 1e-8
        if name.startswith('weekly_lag'):
            mode = name[len('weekly_lag_'):].rsplit('_', 1)[0]
            target = read(output / f'{mode}_{bp}', 'nav')
            weekly = read(output / f'weekly_{bp}', 'nav')
            for row in read(folder, 'weights').to_dict('records'):
                year = row['calibration_year']
                a = target.loc[target.trade_date.map(lambda d: d.year == year), 'exposure']
                b = weekly.loc[weekly.trade_date.map(lambda d: d.year == year), 'exposure']
                weight = .1 if a.empty or b.empty or b.mean() <= 0 else .1 * min(1., a.mean() / b.mean())
                assert abs(weight - row['weight']) < 1e-12, 'lag calibration used future year'
        print(name, reports[name], flush=True)
    con.close()
    result = dict(status='passed', accounts=reports,
        checks=['hashes', 'calendar', 'cash', 'T+1', 'no_adds', 'shares', 'entitlements',
            'raw_quote_marks', 'equity', 'cycles', 'entry_predicates', 'dated_fees',
            'no_order_enlargement', 'lag_weights'],
        verifier_sha256=sha256_file(Path(__file__)), run_manifest_sha256=sha256_file(output / 'manifest.json'))
    _write_json(output.parent / 'CALENDAR-ACCOUNT-VALIDATION.json', result)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    run(parser.parse_args().output)
