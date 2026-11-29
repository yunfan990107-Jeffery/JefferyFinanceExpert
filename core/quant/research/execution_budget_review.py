"""Independent D48 order transforms, cash journal and economic ledger checks."""
from pathlib import Path
import argparse
import json
import xml.etree.ElementTree as ET
import numpy as np
import pandas as pd
from core.quant.contracts import OrderSide
from core.quant.engine.costs import CostModel
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.budgeted_add_review import validate_ledger
from core.quant.research.strategy_one_d48 import OUTPUT


def verify_archive(folder):
    folder = Path(folder)
    saved = json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
    counts = {}
    for family in ['output_hashes', 'source_hashes', 'code_hashes', 'invalid_attempt_hashes']:
        for name, digest in saved.get(family, {}).items():
            path = folder/name if family in ['output_hashes', 'invalid_attempt_hashes'] else Path(name)
            resolved = path.resolve()
            if not (resolved.is_relative_to(folder.resolve()) or resolved.is_relative_to(Path.cwd().resolve())):
                raise ValueError('archive path outside workspace')
            if r._sha256(resolved) != digest:
                raise ValueError(f'{family} drift: {name}')
        counts[family] = len(saved.get(family, {}))
    return counts


def seal_archive():
    if (OUTPUT/'manifest.json').exists():
        print('[D48] immutable archive verified', verify_archive(OUTPUT)); return
    registry = json.loads((OUTPUT/'trial_registry.json').read_text(encoding='utf-8'))
    review_result = json.loads((OUTPUT/'independent_review.json').read_text(encoding='utf-8'))
    if review_result['status'] != 'passed' or len(review_result['accounts']) != 8:
        raise ValueError('independent review incomplete')
    root = ET.parse(OUTPUT/'regression.xml').getroot()
    suites = list(root.iter('testsuite'))
    if not suites or any(int(s.get('failures',0))+int(s.get('errors',0)) for s in suites):
        raise ValueError('regression failed')
    report = Path('docs/quant/strategies/strategy-01-double5-cash-value-breadth/execution-budget-findings-2026-10-18.md')
    for required in [report, OUTPUT/'README.md']:
        if not required.is_file():
            raise ValueError('missing final report')
    from core.quant.research.strategy_one_d47_audit import verify_manifest, FOLDERS
    cache = {}
    proofs = {name: verify_manifest(Path('research/backtests')/name, cache) for name in FOLDERS}
    r._write_json(OUTPUT/'prior_archive_verification.json', dict(archives=proofs, unique_files=len(cache)))
    sources = dict(registry['sources'], **registry['dependencies'])
    for file in [report, Path('core/quant/engine/broker.py'), Path('core/quant/research/budgeted_add_review.py'),
            Path('tests/quant/research/test_execution_budget.py')]:
        sources[str(file)] = r._sha256(file)
    code = dict(registry['code'])
    code[str(Path(__file__))] = r._sha256(Path(__file__))
    outputs, invalid = {}, {}
    for file in OUTPUT.rglob('*'):
        if not file.is_file() or file == OUTPUT/'manifest.json':
            continue
        name = file.relative_to(OUTPUT).as_posix()
        (invalid if name.startswith('invalid-numpy-rounding/') else outputs)[name] = r._sha256(file)
    r._write_json(OUTPUT/'manifest.json', dict(status='completed_no_upgrade', formal_strategy='unchanged D23/v3',
        identity=registry['identity'], output_hashes=outputs, source_hashes=sources, code_hashes=code,
        invalid_attempt_hashes=invalid, invalid_attempts_are_performance_evidence=False,
        regression_tests=sum(int(s.get('tests',0)) for s in suites)))
    print('[D48] archive sealed', verify_archive(OUTPUT), flush=True)


def validate_intervals(intervals, curves):
    rebuilt_p = []
    years = {'full': (2016,2026), '2021-2024': (2021,2024), '2025-2026': (2025,2026)}
    for row in intervals.itertuples():
        a, b = curves[row.candidate_id], curves[row.reference]
        if not pd.to_datetime(a.trade_date).equals(pd.to_datetime(b.trade_date)):
            raise ValueError('interval calendar mismatch')
        dates = pd.DatetimeIndex(a.trade_date)[1:]
        delta = np.diff(np.log(a.equity.to_numpy(float)))-np.diff(np.log(b.equity.to_numpy(float)))
        low, high = years[row.period]
        delta = delta[(dates.year >= low)&(dates.year <= high)]
        if len(delta) != row.calendar_dates or len(delta) != row.observed_dates:
            raise ValueError('interval calendar coverage')
        if row.seed != 7 or row.samples != 1000 or row.requested_block_length != 60:
            raise ValueError('interval registry parameters')
        length = min(60, len(delta)); rng = np.random.default_rng(7)
        starts = rng.integers(0, len(delta)-length+1, size=(1000, int(np.ceil(len(delta)/length))))
        indices = (starts[:,:,None]+np.arange(length)).reshape(1000,-1)[:,:len(delta)]
        draws = delta[indices].mean(axis=1)
        estimate = delta.mean()
        p = (1+(np.abs(draws-estimate) >= abs(estimate)).sum())/1001
        expected = [estimate, *np.quantile(draws, [.025,.975]), p]
        if not np.allclose(expected, [row.estimate, row.lower, row.upper, row.p_centered], rtol=0, atol=1e-12):
            raise ValueError('interval numeric mismatch')
        rebuilt_p.append(p)
    order = np.argsort(rebuilt_p); corrected = np.zeros(len(order)); maximum = 0.
    for rank, index in enumerate(order):
        maximum = max(maximum, min(1., rebuilt_p[index]*(len(order)-rank)))
        corrected[index] = maximum
    if not np.allclose(corrected, intervals.holm_p, rtol=0, atol=1e-12):
        raise ValueError('interval Holm family')
    return len(intervals)


def _fees(price, q, costs, side='buy'):
    return (round(max(price*q*costs.commission_rate, costs.min_commission), 2)
        + round(price*q*costs.transfer_fee_rate, 2)
        + (round(price*q*costs.stamp_duty_rate, 2) if side == 'sell' else 0.))


def validate_orders(requests, batches, source, orders, attempts, curve, quotes, costs, mode):
    frames = []
    for frame in [requests, batches, source, orders, attempts, curve, quotes]:
        frame = frame.copy()
        for field in ['trade_date', 'signal_date', 'target_date']:
            if field in frame:
                frame[field] = frame[field].map(str)
        frames.append(frame)
    requests, batches, source, orders, attempts, curve, quotes = frames
    quote = quotes.set_index(['trade_date', 'ts_code'])
    capital = curve.set_index('trade_date')
    calendar = list(curve.trade_date)[1:]
    next_day = dict(zip(calendar[:-1], calendar[1:]))
    if requests.order_id.duplicated().any() or source.order_id.duplicated().any() or orders.order_id.duplicated().any():
        raise ValueError('duplicate order identities')
    source_map = source.set_index('order_id')
    req_map = requests.set_index('order_id')
    def reserve(q, close):
        if q == 0:
            return 0.
        price = round(float(close)*(1+costs.slippage_rate), 4)
        return price*q*1.002 + _fees(price, q, costs)
    for day, group in requests.groupby('signal_date', sort=False):
        cash = float(capital.loc[day, 'cash'])
        total = sum(reserve(x.original_quantity, quote.loc[(day, x.ts_code), 'close']) for x in group.itertuples())
        batch = batches.set_index('trade_date').loc[day]
        if abs(batch.original_reserve-total) > 1e-6 or abs(batch.cash-cash) > 1e-6:
            raise ValueError('batch reserve/cash')
        before = cash
        for x in group.itertuples():
            original = source_map.loc[x.order_id]
            close = float(quote.loc[(day, x.ts_code), 'close'])
            if original.side != 'buy' or original.quantity != x.original_quantity or original.ts_code != x.ts_code:
                raise ValueError('source buy order mismatch')
            if abs(x.close-close) > 1e-8 or abs(x.batch_cash-cash) > 1e-6:
                raise ValueError('noncausal reserve price/cash')
            debit = reserve(x.quantity, close)
            if abs(x.reserve-debit) > 1e-6 or abs(x.original_reserve-reserve(x.original_quantity, close)) > 1e-6:
                raise ValueError('reserve calculation')
            if (x.quantity < 0 or x.quantity > x.original_quantity or x.quantity % costs.lot_size
                    or abs(x.budget_before-before) > 1e-6 or abs(x.budget_after-(before-debit)) > 1e-6):
                raise ValueError('order quantity/budget chain')
            if mode in ['baseline', 'weight9'] and x.quantity != x.original_quantity:
                raise ValueError('unauthorized control order transform')
            if mode == 'priority':
                if debit > before+1e-6 or (x.quantity < x.original_quantity
                        and reserve(x.quantity+costs.lot_size, close) <= before-1e-6):
                    raise ValueError('nonmaximal priority order')
            if mode == 'proportional':
                expected = int(x.original_quantity*x.scale//costs.lot_size)*costs.lot_size
                if expected != x.quantity or not 0 <= x.scale <= min(1., cash/total)+1e-12:
                    raise ValueError('nonproportional order')
            before -= debit
        if mode == 'proportional' and group.scale.nunique() != 1:
            raise ValueError('unequal batch scale')
        if mode in ['priority', 'proportional'] and before < -1e-6:
            raise ValueError('overbudget policy')
        if abs(batch.final_reserve - (cash-before)) > 1e-6:
            raise ValueError('final batch reserve')
    expected_ids = set()
    for x in source.itertuples():
        if x.signal_date not in next_day:
            continue  # original engine drops last-date next-open requests
        if x.side == 'buy' and req_map.loc[x.order_id, 'quantity'] == 0:
            continue
        expected_ids.add(x.order_id)
    if set(orders.order_id) != expected_ids:
        raise ValueError('scheduled order set')
    for x in orders.itertuples():
        original = source_map.loc[x.order_id]
        for field in ['ts_code', 'side', 'signal_date', 'persistent', 'reason', 'price_field']:
            a, b = getattr(x, field), original[field]
            if not ((pd.isna(a) and pd.isna(b)) or a == b):
                raise ValueError('order field changed: '+field)
        expected = req_map.loc[x.order_id, 'quantity'] if x.side == 'buy' else original.quantity
        if x.quantity != expected or x.target_date != next_day[x.signal_date]:
            raise ValueError('order quantity/date changed')
    for day, group in attempts.groupby('trade_date', sort=False):
        previous = None
        for x in group.itertuples():
            if x.cash_before < -1e-6 or x.cash_after < -1e-6 or x.trade_date <= x.signal_date:
                raise ValueError('cash / next-open')
            if previous is not None and abs(previous-x.cash_before) > 1e-6:
                raise ValueError('cash journal discontinuity')
            if (day, x.ts_code) not in quote.index:
                if (x.status != 'rejected' or x.reject_reason != 'data_quality' or x.filled_quantity
                        or abs(x.cash_after-x.cash_before) > 1e-6 or not pd.isna(x.reference_price)):
                    raise ValueError('missing quote journal')
                previous = x.cash_after
                continue
            close_open = float(quote.loc[(day, x.ts_code), 'open'])
            price = round(close_open*(1+costs.slippage_rate*(1 if x.side == 'buy' else -1)), 4)
            if abs(x.reference_price-close_open) > 1e-8:
                raise ValueError('reference open')
            if x.status == 'filled':
                expected_change = price*x.filled_quantity*(1 if x.side == 'sell' else -1)-_fees(price, x.filled_quantity, costs, x.side)
            else:
                if x.filled_quantity:
                    raise ValueError('rejected fill')
                expected_change = 0.
            if abs(x.cash_after-x.cash_before-expected_change) > 1e-6:
                raise ValueError('cash journal debit')
            if x.side == 'buy':
                debit = price*x.executable_capacity_quantity+_fees(price, x.executable_capacity_quantity, costs)
                if abs(x.estimated_debit-debit) > 1e-6:
                    raise ValueError('cash debit estimate')
                if x.reject_reason == 'insufficient_cash' and debit <= x.cash_before+1e-9:
                    raise ValueError('false cash rejection')
                if x.status == 'filled' and debit > x.cash_before+1e-6:
                    raise ValueError('borrowed cash')
            previous = x.cash_after
        if abs(previous-float(capital.loc[day, 'cash'])) > 1e-6:
            raise ValueError('cash journal does not close to curve')
    return dict(requests=len(requests), batches=len(batches), scheduled_orders=len(orders), attempts=len(attempts))


def review():
    if (OUTPUT/'manifest.json').exists():
        print('[D48] immutable archive verified', verify_archive(OUTPUT)); return
    registry = json.loads((OUTPUT/'trial_registry.json').read_text(encoding='utf-8'))
    for family in ['code', 'sources', 'dependencies']:
        for path, digest in registry[family].items():
            if r._sha256(Path(path)) != digest:
                raise ValueError('research source drift: '+path)
    if r._sha256(OUTPUT/'SPEC.md') != registry['spec']:
        raise ValueError('specification drift')
    quotes = pd.read_parquet(OUTPUT/'audit_quotes.parquet')
    reports, diagnostics = {}, []
    for name in registry['trials']:
        folder = OUTPUT/name
        marker = json.loads((folder/'complete.json').read_text(encoding='utf-8'))
        if marker['identity'] != registry['identity']:
            raise ValueError('account identity')
        for file, digest in marker['hashes'].items():
            if r._sha256(folder/file) != digest:
                raise ValueError('account artifact drift: '+str(folder/file))
        read = lambda file: pd.read_csv(folder/(file+'.csv'))
        audit = json.loads((folder/'audit.json').read_text(encoding='utf-8'))
        costs = CostModel.from_dict(audit['costs'])
        fills, curve, trades = read('fills'), read('equity'), read('trades')
        needed = set(read('source_orders').ts_code)
        subset = quotes.loc[quotes.ts_code.isin(needed)]
        reports[name] = dict(ledger=validate_ledger(fills, read('corporate_actions'), pd.DataFrame(), curve, subset, costs, trades),
            orders=validate_orders(read('requests'), read('batches'), read('source_orders'), read('orders'),
                read('attempts'), curve, subset, costs, name.split('_')[0]))
        requests = read('requests').drop(columns=['mode'])
        attempts = read('attempts')
        buys = attempts.loc[attempts.side.eq('buy')].merge(requests, on=['order_id', 'ts_code'],
            suffixes=('_attempt', '_request'), validate='one_to_one')
        if len(buys) != len(attempts.loc[attempts.side.eq('buy')]):
            raise ValueError('unlinked buy decision')
        buys['open_gap_pct'] = 100*(buys.reference_price/buys.close-1)
        buys['cash_margin'] = buys.cash_before-buys.estimated_debit
        buys['debit_minus_reserve'] = buys.estimated_debit-buys.reserve
        buys.to_csv(folder/'buy_attempt_diagnostics.csv', index=False)
        rejected = buys.loc[buys.reject_reason.eq('insufficient_cash')]
        diagnostics.append(dict(candidate_id=name, cash_rejections=len(rejected),
            rejected_above_reserve=int(rejected.debit_minus_reserve.gt(1e-6).sum()),
            rejected_signal_budget_shortfall=int(rejected.reserve.gt(rejected.budget_before+1e-6).sum()),
            median_rejected_open_gap_pct=float(rejected.open_gap_pct.median()),
            worst_cash_shortfall=float(-rejected.cash_margin.min()) if len(rejected) else 0.,
            summed_shortfalls=float(-rejected.cash_margin.sum()),
            changed_orders=int(requests.quantity.lt(requests.original_quantity).sum())))
        # Independent account metrics and counts, plus source baseline exact reproduction.
        saved = json.loads((folder/'metrics.json').read_text(encoding='utf-8'))
        values = curve.equity.to_numpy(float)
        dd = float((1-values/np.maximum.accumulate(values)).max())
        annual = float((values[-1]/values[0])**(252/(len(values)-1))-1)
        if abs(dd-saved['max_drawdown']) > 1e-10 or abs(annual-saved['annualized_return']) > 1e-10:
            raise ValueError('account metric mismatch')
        for segment, (lo, hi) in r.SEGMENTS.items():
            part = curve.loc[pd.to_datetime(curve.trade_date).dt.date.between(lo, hi)]
            v = part.equity.to_numpy(float)
            years = (pd.Timestamp(part.trade_date.iloc[-1])-pd.Timestamp(part.trade_date.iloc[0])).days/365.25
            annual_segment = float((v[-1]/v[0])**(1/years)-1)
            dd_segment = float((1-v/np.maximum.accumulate(v)).max())
            if not np.allclose([annual_segment, dd_segment], [saved[segment+'_portfolio_annualized_return'],
                    saved[segment+'_portfolio_max_drawdown']], rtol=0, atol=1e-10):
                raise ValueError('segment metrics')
        if saved['closed_event_count'] != len(trades) or saved['cash_rejections'] != len(rejected):
            raise ValueError('account counts mismatch')
        print('[D48 review]', name, reports[name], flush=True)
    pd.DataFrame(diagnostics).to_csv(OUTPUT/'cash_rejection_diagnostics.csv', index=False)
    curves = {name: pd.read_csv(OUTPUT/name/'equity.csv') for name in registry['trials']}
    intervals_checked = validate_intervals(pd.read_csv(OUTPUT/'intervals.csv'), curves)
    r._write_json(OUTPUT/'independent_review.json', dict(status='passed', accounts=reports,
        independently_rebuilt_intervals=intervals_checked,
        caveat='economic ledger includes receivables; free-cash attempt balances are separately checked, not inferred from ex-date alone'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(); parser.add_argument('--seal', action='store_true')
    if parser.parse_args().seal:
        seal_archive()
    else:
        review()
