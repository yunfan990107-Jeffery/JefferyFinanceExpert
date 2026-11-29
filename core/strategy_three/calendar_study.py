"""Registered ten-account timing study; no label-derived universe or ranking."""
import argparse
from dataclasses import asdict
from datetime import date, timedelta
import json
from pathlib import Path
import time

import duckdb
import numpy as np
import pandas as pd

from core.strategy_three.calendar_account import CalendarAccount, lag_weight
from core.strategy_two.analysis import holm
from core.strategy_two.inputs import ROOT, sha256_file, _write_json


BASE = ROOT / 'research/backtests/2026-10-25-strategy-three-b1'
BUNDLE = ROOT / 'data/strategy_three/2026-10-25-b1-v1'
MODES = ('weekly', 'strict_four', 'strict_plus_v2')


def bootstrap(values, *, samples=10000, block=60, seed=20261027):
    values = np.asarray(values, dtype=float)
    if not len(values) or not np.isfinite(values).all():
        raise ValueError('finite full daily comparison required')
    if 2 / (samples + 1) * 8 >= .05:
        raise ValueError('insufficient Holm8 bootstrap resolution')
    n = len(values)
    block = min(block, n)
    full, tail = divmod(n, block)
    rng = np.random.default_rng(seed)
    starts = rng.integers(0, n, size=(samples, full + bool(tail)))
    prefix = np.r_[0., np.cumsum(np.r_[values, values[:block]])]
    totals = (prefix[starts[:, :full] + block] - prefix[starts[:, :full]]).sum(axis=1)
    if tail:
        totals += prefix[starts[:, -1] + tail] - prefix[starts[:, -1]]
    means = totals / n
    low, high = np.quantile(means, [.025, .975])
    p = min(1., 2 * (min(int((means <= 0).sum()), int((means >= 0).sum())) + 1) / (samples + 1))
    return dict(mean=float(values.mean()), low=float(low), high=float(high), p_value=float(p))


def checked_parts(folder, key, identities):
    path = folder / 'manifest.json'
    manifest = json.loads(path.read_text(encoding='utf-8'))
    if manifest['status'] != 'complete':
        raise ValueError('complete source required')
    identities[str(path)] = sha256_file(path)
    paths = []
    for part in manifest[key]:
        p = folder / part['path']
        digest = sha256_file(p)
        if digest != part['sha256']:
            raise ValueError('frozen part drift: ' + str(p))
        identities[str(p)] = digest
        paths.append(str(p))
    return manifest, paths


def build_inputs(output, identities):
    source, quotes = checked_parts(BUNDLE, 'parts', identities)
    _, strict = checked_parts(BASE / 'strict-b1-v1', 'signal_parts', identities)
    _, exits = checked_parts(BASE / 'exit-v1', 'feature_parts', identities)
    _, context = checked_parts(BASE / 'entry-quality-v2', 'context_parts', identities)
    for name, digest in source['snapshot_hashes'].items():
        path = BUNDLE / name
        if sha256_file(path) != digest:
            raise ValueError('snapshot drift')
        identities[str(path)] = digest
    for name in ('core/quant/contracts.py', 'core/quant/engine/broker.py',
                 'core/quant/engine/constraints.py', 'core/quant/engine/costs.py',
                 'core/quant/engine/portfolio.py', 'core/quant/engine/corporate_actions.py'):
        path = ROOT / name
        digest = sha256_file(path)
        if digest != source['dependencies']['current_hashes'][name]:
            raise ValueError('frozen execution dependency drift: ' + name)
        identities[str(path)] = digest
    for path in [Path(__file__), ROOT / 'core/strategy_three/calendar_account.py',
                 ROOT / 'core/strategy_three/profit_rules.py', ROOT / 'core/strategy_three/exit_rules.py',
                 ROOT / 'core/strategy_two/costs.py', BASE / 'CALENDAR-ACCOUNT-PROTOCOL.md']:
        identities[str(path)] = sha256_file(path)
    con = duckdb.connect()
    con.execute('SET threads=4')
    con.execute("SET memory_limit='3GB'")
    for name, paths in [('q', quotes), ('s', strict), ('e', exits), ('c', context)]:
        con.read_parquet(paths).create_view(name)
    con.execute('''CREATE TEMP TABLE inputs AS SELECT
        q.ts_code,q.trade_date,q.open,q.high,q.low,q.close,q.volume_shares,
        q.up_limit,q.down_limit,q.is_suspended,q.is_entry_eligible,q.is_tradable,
        q.adj_factor,q.continuous_close,q.continuous_low,q.legacy_v2,
        s.strict_four,e.exit_bbi,e.exit_two_bulls,c.cash_hit
        FROM q JOIN s USING(ts_code,trade_date) JOIN e USING(ts_code,trade_date)
        JOIN c USING(ts_code,trade_date)''')
    expected = sum(p['rows'] for p in source['parts'])
    actual, unique = con.execute('SELECT count(*),count(DISTINCT (ts_code,trade_date)) FROM inputs').fetchone()
    if actual != expected or unique != expected:
        raise ValueError('joined input loss or duplicate')
    nulls = con.execute('''SELECT count(*) FROM inputs WHERE cash_hit IS NULL
        OR strict_four IS NULL OR legacy_v2 IS NULL OR exit_bbi IS NULL''').fetchone()[0]
    if nulls:
        raise ValueError('incomplete label-free context/features')
    folder = output / 'inputs'
    folder.mkdir()
    parts = []
    for year in range(2016, 2027):
        path = folder / f'{year}.parquet'
        con.sql(f'SELECT * FROM inputs WHERE year(trade_date)={year} ORDER BY trade_date,ts_code').write_parquet(str(path), compression='zstd')
        parts.append(dict(path=str(path.relative_to(output)), sha256=sha256_file(path)))
    con.close()
    return [date.fromisoformat(d) for d in source['calendar']], parts


def export_account(account, folder):
    folder.mkdir()
    for name in ('nav', 'orders', 'decisions', 'fills', 'closed', 'holdings', 'census', 'weights'):
        pd.DataFrame(getattr(account, name)).to_parquet(folder / f'{name}.parquet', index=False)
    final = account.calendar[-1]
    pd.DataFrame([account.cycle_row(c, final) for c in account.cycles.values()]).to_parquet(folder / 'open.parquet', index=False)
    rights = []
    for key, entitlement in account.book._entitlements.items():
        a = entitlement.action
        rights.append(dict(action_id=key, ts_code=a.ts_code, record_date=a.record_date,
            ex_date=a.ex_date, pay_date=a.pay_date, list_date=a.list_date,
            base_shares=entitlement.base_shares, cash_amount=entitlement.cash_amount,
            stock_shares=entitlement.stock_shares, cash_accrued=entitlement.cash_accrued,
            cash_settled=entitlement.cash_settled, stock_accrued=entitlement.stock_accrued,
            stock_listed=entitlement.stock_listed,
            tax_approximation=a.uses_cash_tax_approximation))
    pd.DataFrame(rights).to_parquet(folder / 'rights.parquet', index=False)
    pd.DataFrame([asdict(e) for e in account.book.events]).to_parquet(folder / 'corporate_actions.parquet', index=False)


def summarize(account, name):
    nav = pd.DataFrame(account.nav)
    equity = nav.equity.to_numpy()
    previous = np.r_[account.portfolio.initial_capital, equity[:-1]]
    returns = equity / previous - 1
    peak = np.maximum.accumulate(np.r_[account.portfolio.initial_capital, equity])[1:]
    years = (account.calendar[-1] - (account.calendar[0] - timedelta(days=1))).days / 365.25
    closed = pd.DataFrame(account.closed)
    ret = closed.net_return if len(closed) else pd.Series(dtype=float)
    losses = ret[ret < 0]
    row = dict(account=name, final_equity=float(equity[-1]),
        cagr=float((equity[-1] / account.portfolio.initial_capital) ** (1 / years) - 1),
        max_drawdown=float((1 - equity / peak).max()), mean_daily_return=float(returns.mean()),
        mean_exposure=float(nav.exposure.mean()), mean_cash_ratio=float((nav.cash / nav.equity).mean()),
        closed_trades=len(ret), open_cycles=len(account.cycles),
        win_rate=float((ret > 0).mean()) if len(ret) else None,
        mean_trade=float(ret.mean()) if len(ret) else None,
        median_trade=float(ret.median()) if len(ret) else None,
        es5=float(ret.nsmallest(max(1, int(np.ceil(len(ret) * .05)))).mean()) if len(ret) else None,
        profit_factor=float(-ret[ret > 0].sum() / losses.sum()) if len(losses) else None,
        buy_fills=sum(f['side'] == 'buy' for f in account.fills),
        rejected=sum(d['status'] != 'filled' for d in account.decisions),
        fees=sum(f['commission'] + f['stamp_duty'] + f['transfer_fee'] for f in account.fills))
    annual = []
    for year in sorted({d.year for d in account.calendar}):
        mask = nav.trade_date.map(lambda d: d.year == year).to_numpy()
        r = returns[mask]
        annual.append(dict(account=name, year=year, net_return=float(np.prod(1 + r) - 1),
            mean_exposure=float(nav.loc[mask, 'exposure'].mean()),
            mean_daily_return=float(r.mean()), days=int(mask.sum())))
    return row, annual, returns


def analyze(accounts, output):
    summary, annual, daily = [], [], {}
    for name, account in accounts.items():
        row, years, daily[name] = summarize(account, name)
        summary.append(row)
        annual.extend(years)
    comparisons = []
    calendar = np.array(accounts['weekly_10'].calendar)
    for bp in (10, 20):
        for mode in MODES[1:]:
            target = f'{mode}_{bp}'
            for kind, control in [('primary', f'weekly_{bp}'), ('lag_exposure', f'weekly_lag_{mode}_{bp}')]:
                mask = np.ones(len(calendar), dtype=bool) if kind == 'primary' else np.array([d.year > 2016 for d in calendar])
                delta = (daily[target] - daily[control])[mask]
                days = calendar[mask]
                leave = [float(delta[np.array([d.year != y for d in days])].mean()) for y in {d.year for d in days}]
                comparisons.append(dict(target=target, control=control, kind=kind,
                    **bootstrap(delta), worst_leave_one_year_mean=min(leave),
                    exposure_difference=float(np.mean([r['exposure'] for r, use in zip(accounts[target].nav, mask) if use])) -
                        float(np.mean([r['exposure'] for r, use in zip(accounts[control].nav, mask) if use]))))
    for row, adjusted in zip(comparisons, holm([r['p_value'] for r in comparisons], family_size=8)):
        row['holm_p'] = adjusted
    pd.DataFrame(summary).to_csv(output / 'summary.csv', index=False)
    pd.DataFrame(annual).to_csv(output / 'annual.csv', index=False)
    pd.DataFrame(comparisons).to_csv(output / 'comparisons.csv', index=False)
    by_name = {r['account']: r for r in summary}
    candidates = []
    for mode in MODES[1:]:
        passed = True
        for bp in (10, 20):
            target, control = by_name[f'{mode}_{bp}'], by_name[f'weekly_{bp}']
            passed &= target['cagr'] > 0 and target['cagr'] - control['cagr'] >= .02
            passed &= target['max_drawdown'] - control['max_drawdown'] <= .02
        primary = next(r for r in comparisons if r['target'] == f'{mode}_10' and r['kind'] == 'primary')
        passed &= primary['holm_p'] < .05 and primary['low'] > 0 and primary['worst_leave_one_year_mean'] > 0
        candidates.append(dict(mode=mode, research_queue_pass=bool(passed)))
    _write_json(output / 'candidate-checks.json', candidates)
    return summary, candidates


def run(output):
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh output required')
    output.mkdir(parents=True)
    started = time.monotonic()
    identities = {}
    manifest = dict(status='running', phase='inputs', source_identities=identities,
        historical_exploratory=True, goal_complete=False, production_changed=False,
        full_cost_resimulation_20bp=True, initial_capital=1_000_000.,
        bootstrap=dict(samples=10000, block=60, seed=20261027, family=8))
    _write_json(output / 'manifest.json', manifest)
    try:
        calendar, parts = build_inputs(output, identities)
        manifest.update(input_parts=parts, phase='accounts')
        _write_json(output / 'manifest.json', manifest)
        actions = pd.read_parquet(BUNDLE / 'actions.parquet')
        accounts = {}
        for bp in (10, 20):
            for mode in MODES:
                accounts[f'{mode}_{bp}'] = CalendarAccount(calendar, mode, slippage=bp / 10000, actions=actions)
            for mode in MODES[1:]:
                accounts[f'weekly_lag_{mode}_{bp}'] = CalendarAccount(calendar, 'weekly', slippage=bp / 10000, actions=actions)
        for part in parts:
            frame = pd.read_parquet(output / part['path'])
            frame['trade_date'] = pd.to_datetime(frame.trade_date).dt.date
            for day, group in frame.groupby('trade_date', sort=True):
                bars = group.set_index('ts_code', drop=False)
                if day == calendar[0] or day.year != calendar[calendar.index(day) - 1].year:
                    for bp in (10, 20):
                        for mode in MODES[1:]:
                            acc = accounts[f'weekly_lag_{mode}_{bp}']
                            acc.weight = lag_weight(day.year, accounts[f'{mode}_{bp}'].nav, accounts[f'weekly_{bp}'].nav)
                            acc.weights.append(dict(effective_date=day, calibration_year=day.year - 1, weight=acc.weight))
                for account in accounts.values():
                    account.step(day, bars)
            manifest['last_date'] = day.isoformat()
            _write_json(output / 'manifest.json', manifest)
            print(json.dumps(dict(year=day.year, accounts=len(accounts), elapsed=round(time.monotonic() - started, 1))), flush=True)
        for name, account in accounts.items():
            export_account(account, output / name)
        summary, candidates = analyze(accounts, output)
        manifest.update(status='complete', phase='complete', accounts=list(accounts),
            elapsed_seconds=time.monotonic() - started, candidates=candidates,
            artifacts={str(p.relative_to(output)): sha256_file(p) for p in output.rglob('*') if p.is_file() and p.name != 'manifest.json'})
        _write_json(output / 'manifest.json', manifest)
        print(json.dumps(summary, ensure_ascii=False), flush=True)
    except Exception as exc:
        manifest.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        _write_json(output / 'manifest.json', manifest)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=BASE / 'calendar-account-v1')
    run(parser.parse_args().output)
