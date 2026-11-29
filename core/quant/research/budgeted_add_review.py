"""Independent D46 total-economic-cash ledger: multiple buys, original clock."""
import numpy as np
import pandas as pd
from collections import deque
from core.quant.contracts import OrderSide


def _groups(frame, column):
    if frame.empty:
        return {}
    return {str(day): part.to_dict('records') for day, part in frame.groupby(column)}


def validate_ledger(fills, actions, samples, curve, quotes, costs, trades=None):
    frames = []
    for frame in [fills, actions, samples, curve, quotes]:
        frame = frame.copy()
        for name in ['trade_date', 'effective_date', 'entry_date']:
            if name in frame:
                frame[name] = frame[name].map(str)
        frames.append(frame)
    fills, actions, samples, curve, quotes = frames
    quote = quotes.set_index(['ts_code', 'trade_date'])
    if quote.index.has_duplicates:
        raise ValueError('duplicate independent quotes')
    by_fill, by_action, by_sample = _groups(fills, 'trade_date'), _groups(actions, 'effective_date'), _groups(samples, 'trade_date')
    cash = 1e6
    positions, last = {}, {}
    checked = added = 0
    closed = []
    recent = deque(maxlen=10)
    for day, equity in zip(curve.trade_date, curve.equity):
        recent.append(day)
        for event in by_action.get(day, []):
            cash += event['cash_amount']
            positions[event['ts_code']]['shares'] += event['stock_shares']
            positions[event['ts_code']]['proceeds'] += event['cash_amount']
        for fill in by_fill.get(day, []):
            code = fill['ts_code']
            p = positions.setdefault(code, dict(shares=0, cost=0., entry_date=None, last_buy=None, adds=0, invested=0.))
            side, q, price = OrderSide(fill['side']), int(fill['quantity']), float(fill['price'])
            bar = quote.loc[(code, day)]
            if abs(price - costs.fill_price(side, float(bar.open))) > 1e-7:
                raise ValueError('next-open fill price')
            fees = costs.costs(side, price, q)
            for name in ['commission', 'stamp_duty', 'transfer_fee']:
                if abs(fill[name] - getattr(fees, name)) > 1e-7:
                    raise ValueError('fill fees')
            debit = q*price + fees.total
            if side == OrderSide.BUY:
                if q % costs.lot_size:
                    raise ValueError('buy lots')
                if p['shares'] == 0:
                    if fill['reason'] != 'entry':
                        raise ValueError('add without initial position')
                    p.update(entry_date=day, adds=0, invested=0., gross_bought=0., proceeds=0.)
                    p.update(peak=0., pullback=False, previous_close=np.nan, previous_ma5=np.nan)
                else:
                    if not fill['reason'].startswith('d46_add_') or p['adds']:
                        raise ValueError('more than one add')
                    p['adds'] += 1
                    added += 1
                p['last_buy'] = day
                p['gross_bought'] += q*price
                p['shares'] += q; p['cost'] += debit; p['invested'] += debit; cash -= debit
            else:
                if q > p['shares'] or day <= p['last_buy']:
                    raise ValueError('sell shares / T+1')
                p['cost'] *= 1-q/p['shares']; p['shares'] -= q; cash += q*price-fees.total
                p['proceeds'] += q*price-fees.total
                if p['shares'] == 0:
                    pnl = p['proceeds']-p['invested']
                    closed.append(dict(ts_code=code, entry_date=p['entry_date'], exit_date=day,
                        net_pnl=round(pnl, 2), return_pct=round(100*pnl/p['gross_bought'], 4)))
        value = cash
        market_value = 0.
        for code, p in positions.items():
            if p['shares'] <= 0:
                continue
            if (code, day) in quote.index:
                price = float(quote.loc[(code, day), 'close'])
                if np.isfinite(price) and price > 0:
                    last[code] = price
            value += p['shares'] * last.get(code, 0.)
            market_value += p['shares'] * last.get(code, 0.)
        if abs(value-float(equity)) > 1e-5:
            raise ValueError(f'equity reconstruction {day}: {value} != {equity}')
        if abs(market_value-float(curve.loc[curve.trade_date.eq(day), 'market_value'].iloc[0])) > 1e-5:
            raise ValueError('market value reconstruction')
        cohort = [p for code, p in positions.items() if p['shares'] > 0 and p['cost'] > 0
            and p['last_buy'] in recent and (code, day) in quote.index]
        cohort_value = sum(p['shares']*float(quote.loc[(code, day), 'close']) for code, p in positions.items()
            if p['shares'] > 0 and p['cost'] > 0 and p['last_buy'] in recent and (code, day) in quote.index)
        cohort_risk = len(cohort) >= 3 and cohort_value < sum(p['cost'] for p in cohort)
        for sample in by_sample.get(day, []):
            code = sample['ts_code']; p = positions[code]
            bar = quote.loc[(code, day)]
            age = int(bar.ordinal)-int(quote.loc[(code, p['entry_date']), 'ordinal'])+1
            if sample['entry_date'] != p['entry_date'] or sample['age'] != age:
                raise ValueError('initial clock reset')
            if sample['total_shares'] != p['shares'] or abs(sample['cost_amount']-p['cost']) > 1e-7:
                raise ValueError('share/cost state')
            if abs(sample['cumulative_buy_cost']-p['invested']) > 1e-7:
                raise ValueError('cumulative actual buy costs')
            close = float(bar.continuous_close)
            p['peak'] = max(p['peak'], close)
            p['pullback'] |= close <= p['peak']*.97
            if abs(sample['peak']-p['peak']) > 1e-8 or bool(sample['pullback_seen']) != p['pullback']:
                raise ValueError('causal peak / pullback')
            if not np.allclose([sample['prior_close'], sample['prior_ma5']],
                    [p['previous_close'], p['previous_ma5']], equal_nan=True, rtol=0, atol=1e-9):
                raise ValueError('prior observation state')
            if bool(sample['cohort_risk']) != cohort_risk:
                raise ValueError('recent cohort risk')
            p['previous_close'], p['previous_ma5'] = close, float(bar.ma5)
            checked += 1
    if trades is not None:
        rebuilt = pd.DataFrame(closed)
        saved = trades.copy()
        for field in ['entry_date', 'exit_date']:
            saved[field] = saved[field].map(str)
        keys = ['ts_code', 'entry_date', 'exit_date']
        joined = rebuilt.merge(saved, on=keys, suffixes=('_r', '_s'), validate='one_to_one')
        if len(joined) != len(rebuilt) or len(joined) != len(saved):
            raise ValueError('closed episode count')
        for field in ['net_pnl', 'return_pct']:
            if not np.allclose(joined[field+'_r'], joined[field+'_s'], rtol=0, atol=1e-6):
                raise ValueError('closed episode economic cashflows')
    return dict(fills=len(fills), equity_dates=len(curve), states=checked, added_episodes=added, closing_equity=value,
        independently_closed_episodes=len(closed))


def validate_budget(samples, requests, orders, curve, quotes, costs, mode, strong_dates=None):
    """Independent quantities/priority using saved account cash and raw close quotes.

    Economic cash is independently rebuilt in validate_ledger. Cash-vs-dividend
    receivable settlement timing is not inferred from ex-date-only action rows;
    the actual free-cash field is used here, and is never treated as receivables.
    """
    frames = []
    for frame in [samples, requests, orders, curve, quotes]:
        frame = frame.copy()
        for name in ['trade_date', 'entry_date', 'signal_date']:
            if name in frame:
                frame[name] = frame[name].map(str)
        frames.append(frame)
    samples, requests, orders, curve, quotes = frames
    quotes = quotes.sort_values(['ts_code', 'trade_date'])
    if 'ma_cross' not in quotes:
        g = quotes.groupby('ts_code', sort=False)
        quotes['ma_cross'] = quotes.ma5.gt(quotes.ma20) & g.ma5.shift().le(g.ma20.shift()) & quotes.ordinal.ge(119)
    quote = quotes.set_index(['ts_code', 'trade_date'])
    capital = curve.set_index('trade_date')
    order_groups = _groups(orders, 'signal_date')
    actual = {(x.ts_code, x.entry_date, x.trade_date): x for x in requests.itertuples()}
    if len(actual) != len(requests):
        raise ValueError('duplicate add request')
    expected = set()
    attempted = set()
    exit_signals = {}
    for x in orders.itertuples():
        if OrderSide(x.side) == OrderSide.SELL:
            exit_signals.setdefault(x.ts_code, []).append(x.signal_date)
    def reserve(q, close):
        price = costs.fill_price(OrderSide.BUY, float(close))
        fees = costs.costs(OrderSide.BUY, price, q).total
        return price*q+fees+.002*price*q
    for day, states in samples.groupby('trade_date', sort=True):
        normal = [o for o in order_groups.get(day, []) if OrderSide(o['side']) == OrderSide.BUY and o['reason'] == 'entry']
        prepaid = sum(reserve(int(o['quantity']), quote.loc[(o['ts_code'], day), 'close']) for o in normal)
        available = float(capital.loc[day, 'cash'])-prepaid
        for row in states.sort_values('ts_code').itertuples():
            key = (row.ts_code, row.entry_date, day)
            episode = (row.ts_code, row.entry_date)
            bar = quote.loc[(row.ts_code, day)]
            nav = float(capital.loc[row.signal_date, 'equity'])
            if abs(row.signal_nav-nav) > 1e-6 or abs(row.equity-float(capital.loc[day, 'equity'])) > 1e-6:
                raise ValueError('signal budget NAV')
            remainder = .1*nav-row.cumulative_buy_cost
            notional = min(.05*nav, remainder, .1*row.equity-row.total_shares*float(bar.close))
            if not np.allclose([row.initial_reserve, row.cash_available, row.budget_remaining, row.max_notional],
                    [prepaid, max(available, 0.), remainder, notional], rtol=0, atol=1e-6):
                raise ValueError(f'budget cash reservation {day} {row.ts_code}: '
                    f'{[row.initial_reserve, row.cash_available, row.budget_remaining, row.max_notional]} != '
                    f'{[prepaid, max(available, 0.), remainder, notional]}')
            crossed = float(bar.continuous_close) > float(bar.ma5) and row.prior_close <= row.prior_ma5
            trigger = ((mode == 'half_fixed5' and row.age == 5)
                or (3 <= row.age <= 10 and mode == 'half_reclaim' and row.pullback_seen and crossed)
                or (3 <= row.age <= 10 and mode == 'half_ma_cross' and bool(bar.ma_cross)))
            if bool(row.trigger) != bool(trigger):
                raise ValueError('causal trigger')
            if strong_dates is not None and bool(row.strong_only) != (day in strong_dates):
                raise ValueError('market regime')
            if row.status == 'requested':
                if not trigger or episode in attempted or row.strong_only or row.cohort_risk:
                    raise ValueError('request trigger / repeated attempt / risk')
                if any(row.entry_date <= d <= day for d in exit_signals.get(row.ts_code, [])):
                    raise ValueError('request during original full exit')
                if not (float(bar.close) > row.average_cost and float(bar.continuous_close) > float(bar.ma5)):
                    raise ValueError('request common cost / MA5 gates')
                if 'is_entry_eligible' in bar and (pd.isna(bar.is_entry_eligible) or not bool(bar.is_entry_eligible)):
                    raise ValueError('request entry eligibility')
                price = costs.fill_price(OrderSide.BUY, float(bar.close))
                quantity = max(int(max(notional, 0.)/price/costs.lot_size), 0)*costs.lot_size
                while quantity > 0 and reserve(quantity, float(bar.close)) > min(max(available, 0.), remainder)+1e-9:
                    quantity -= costs.lot_size
                if quantity != row.quantity or key not in actual or actual[key].quantity != quantity:
                    raise ValueError('request quantity / budget')
                matching = [o for o in order_groups.get(day, []) if o['order_id'] == actual[key].order_id]
                if len(matching) != 1 or matching[0]['quantity'] != quantity or matching[0]['persistent']:
                    raise ValueError('request order missing / persistent retry')
                expected.add(key); attempted.add(episode)
                available -= reserve(quantity, float(bar.close))
    if expected != set(actual):
        raise ValueError('request ledger mismatch')
    return dict(requests=len(expected), states=len(samples), free_cash_source='saved actual cash; economic cash independently rebuilt')


def review():
    """Verify frozen input identity, all ten ledgers, budgets and 30 contrasts."""
    from pathlib import Path
    import json
    import duckdb
    from core.quant.research import strategy_one_d33_rank as r
    from core.quant.research.strategy_one_d46 import OUTPUT, PERIODS, MODES, verify_completed
    from core.quant.research.strategy_one_d31 import FROZEN, market_strong_dates
    from core.quant.data.repository import QuantRepository
    from core.quant.research.matrix import _benchmark
    from core.quant.contracts import Fill
    from core.quant.engine.corporate_actions import CorporateActionEvent
    from core.quant.engine.costs import CostModel
    registry = json.loads((OUTPUT/'trial_registry.json').read_text(encoding='utf-8'))
    if r._sha256(OUTPUT/'SPEC.md') != registry['spec']:
        raise ValueError('spec drift')
    for name, digest in registry['code'].items():
        if r._sha256(Path(__file__).with_name(name)) != digest:
            raise ValueError('D46 code drift')
    for group in ['dependencies', 'source_hashes']:
        for name, digest in registry[group].items():
            if r._sha256(Path(name)) != digest:
                raise ValueError('D46 input/dependency drift: '+name)
    cache = json.loads(Path('research/backtests/2026-10-15-d42-expanded-exits/feature_cache.json').read_text(encoding='utf-8'))
    if r._sha256(Path(cache['path'])) != cache['sha256']:
        raise ValueError('quote cache drift')
    quotes = pd.read_parquet(cache['path'], columns=['ts_code', 'trade_date', 'open', 'close', 'continuous_close', 'ordinal', 'ma5', 'ma20'])
    summary = pd.read_csv(OUTPUT/'comparison.csv')
    if set(summary.candidate_id) != set(registry['core_trials']) or len(summary) != 10:
        raise ValueError('not the ten registered accounts')
    requests = pd.concat([pd.read_csv(OUTPUT/name/'requests.csv') for name in summary.candidate_id], ignore_index=True)
    start, end = [pd.Timestamp(registry['metadata']['period'][v]).date() for v in ['start', 'end']]
    repo = QuantRepository(r.QuantSettings.from_env().db_path, read_only=True)
    try:
        if repo.data_version() != registry['metadata']['database_version']:
            raise ValueError('database version drift')
        benchmark = _benchmark(repo, start, end)
        calendar = repo.load_trade_dates(start, end)
        frozen = json.loads(FROZEN.read_text(encoding='utf-8'))
        if r._sha256(Path(frozen['inputs']['candidate_cache'])) != registry['metadata']['candidate_cache_sha256']:
            raise ValueError('candidate cache drift')
        con = duckdb.connect()
        try:
            context = con.execute('SELECT trade_date,bool_or(breadth_rebound_hit) breadth_rebound_hit FROM read_parquet(?) GROUP BY trade_date',
                [frozen['inputs']['candidate_cache']]).df()
        finally:
            con.close()
        context.trade_date = pd.to_datetime(context.trade_date).dt.date
        strong = {str(d) for d in market_strong_dates(context, repo.load_market_states(start, end, 'market.v1'))}
        flags = repo.load_standard_bars(start, end, sorted(requests.ts_code.unique()))[
            ['ts_code', 'trade_date', 'is_entry_eligible', 'is_st_approx', 'is_tradable']]
    finally:
        repo.close()
    quotes = quotes.merge(flags, on=['ts_code', 'trade_date'], how='left', validate='one_to_one')
    costs = CostModel.load_defaults(); checks = {}; curves = {}
    for row in summary.itertuples():
        folder = OUTPUT/row.candidate_id
        if not verify_completed(folder, registry['identity']):
            raise ValueError('incomplete D46 account')
        fills = pd.read_csv(folder/'fills.csv'); orders = pd.read_csv(folder/'orders.csv')
        actions = pd.read_csv(folder/'corporate_actions.csv'); samples = pd.read_parquet(folder/'samples.parquet')
        trades = pd.read_csv(folder/'trades.csv'); curve = pd.read_csv(folder/'equity.csv')
        requests = pd.read_csv(folder/'requests.csv')
        codes = set(fills.ts_code) | set(orders.ts_code)
        part = quotes.loc[quotes.ts_code.isin(codes)]
        check = validate_ledger(fills, actions, samples, curve, part, costs, trades=trades)
        check['budget'] = validate_budget(samples, requests, orders, curve, part, costs, row.policy, strong)
        typed = []
        for item in fills.to_dict('records'):
            item['side'] = OrderSide(item['side']); item['trade_date'] = pd.Timestamp(item['trade_date']).date()
            typed.append(Fill(**item))
        events = [CorporateActionEvent(x.ts_code, pd.Timestamp(x.effective_date).date(), x.cash_amount, x.stock_shares) for x in actions.itertuples()]
        metrics = r.compute_metrics(curve, typed, corporate_actions=events)
        for name in ['annualized_return', 'max_drawdown', 'sharpe', 'calmar', 'win_rate', 'profit_factor', 'capital_utilization']:
            if not np.isclose(metrics[name], getattr(row, name), equal_nan=True, rtol=0, atol=1e-10):
                raise ValueError('account metrics: '+name)
        for segment, (lo, hi) in r.SEGMENTS.items():
            for name, value in r.portfolio_segment_metrics(curve, lo, hi).items():
                if not np.isclose(value, getattr(row, segment+'_'+name), equal_nan=True, rtol=0, atol=1e-10):
                    raise ValueError('segment metrics')
        if row.policy == 'full10':
            from core.quant.research.strategy_one_d44 import OUTPUT as D44
            for name in ['equity', 'fills']:
                pd.testing.assert_frame_equal(pd.read_csv(folder/(name+'.csv')), pd.read_csv(D44/(row.scope+'_baseline')/(name+'.csv')),
                    check_dtype=False, rtol=0, atol=1e-7)
        checks[row.candidate_id] = check; curves[row.candidate_id] = curve
        print('[D46 review]', row.candidate_id, 'ledger / budget / metrics passed', flush=True)
    intervals = []
    for scope in ['d23', 'top3']:
        for base, modes, family in [('half_none', MODES[2:], 'add_vs_none'), ('half_fixed5', MODES[3:], 'confirmation_vs_time')]:
            for mode in modes:
                name, reference = scope+'_'+mode, scope+'_'+base
                delta = r.paired_log_returns(curves[name], curves[reference])
                for period, lo, hi in PERIODS:
                    days = pd.DatetimeIndex([d for d in calendar if lo <= d.year <= hi])
                    values = delta.loc[(delta.index.year >= lo) & (delta.index.year <= hi)]
                    intervals.append(dict(candidate_id=name, reference=reference, family=family, period=period,
                        **r.calendar_bootstrap(values, days, block_length=60, samples=1000, seed=7)))
    for family in ['add_vs_none', 'confirmation_vs_time']:
        part = [x for x in intervals if x['family'] == family]
        for item, value in zip(part, r.holm_adjust([x['p_centered'] for x in part])):
            item['holm_p'] = value
    pd.testing.assert_frame_equal(pd.DataFrame(intervals), pd.read_csv(OUTPUT/'intervals.csv'), check_dtype=False, rtol=1e-10, atol=1e-12)
    gates = json.loads((OUTPUT/'observation_gates.json').read_text(encoding='utf-8'))
    table = summary.set_index('candidate_id')
    for name, item in gates.items():
        row = table.loc[name]; ref = table.loc[row.scope+'_half_fixed5']
        expected = dict(full_return_higher=bool(row.annualized_return > ref.annualized_return),
            drawdown_not_worse=bool(row.max_drawdown <= ref.max_drawdown), at_least50_actual_adds=bool(row.actual_added_episodes >= 50))
        for segment in ['confirmation', 'final']:
            field = segment+'_portfolio_annualized_return'
            expected[segment+'_return_not_worse'] = bool(row[field] >= ref[field])
        if expected != item['checks'] or item['observation_candidate'] != all(expected.values()) or item['formal_upgrade']:
            raise ValueError('observation gate')
    result = dict(status='passed', accounts=checks, statistical_contrasts=len(intervals), quote_cache_sha256=cache['sha256'],
        eligibility_codes=len(flags.ts_code.unique()), formal_strategy='unchanged D23', review_code_sha256=r._sha256(Path(__file__)))
    r._write_json(OUTPUT/'independent_review.json', result)
    return result


if __name__ == '__main__':
    print(review())
