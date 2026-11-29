"""D58: replace only D23's exit rule on its frozen replay snapshot."""
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

from core.quant.research import strategy_one_final_validation as replay
from core.strategy_resonance.inputs import ROOT, SNAPSHOT, load_prepared, read_json, sha256_file, verify_ids


OUTPUT = ROOT / 'research/backtests/2026-11-07-d58-ma5-exit'
ARCHIVE = SNAPSHOT.parent
VARIANTS = {'ma5': None, 'ma5_stop7': replay.r.FIXED_EXIT_PARAMS['stop_loss_pct']}
TRADE_KEY = ['ts_code', 'signal_date', 'entry_date']


def two_below_dates(bars):
    """Map a confirmed break to its immediately previous valid quote date."""
    valid = (~bars.is_suspended.fillna(False) & np.isfinite(bars.close) & (bars.close > 0))
    quotes = bars.loc[valid, ['ts_code', 'trade_date', 'continuous_close', 'ma5']].sort_values(
        ['ts_code', 'trade_date'])
    if quotes.duplicated(['ts_code', 'trade_date']).any():
        raise ValueError('duplicate effective quote')
    quotes['below'] = (np.isfinite(quotes.ma5) & (quotes.ma5 > 0)
                       & np.isfinite(quotes.continuous_close) & (quotes.continuous_close > 0)
                       & (quotes.continuous_close < quotes.ma5))
    prev = quotes.groupby('ts_code', sort=False)[['below', 'trade_date']].shift()
    confirmed = quotes.below & prev.below.eq(True)
    return dict(zip(zip(quotes.ts_code[confirmed], quotes.trade_date[confirmed]), prev.trade_date[confirmed]))


class MA5Exit:
    def __init__(self, confirmed, stop):
        self.confirmed = confirmed
        self.stop = stop

    def should_exit(self, code, day, position, bar):
        if (self.stop is not None and position.average_cost > 0
                and bar['close'] <= position.average_cost * (1 - self.stop)):
            return 'stop_loss'
        prior = self.confirmed.get((code, day))
        if prior is not None and position.last_buy_date is not None and prior >= position.last_buy_date:
            return 'ma5_two_closes'
        if bar.get('is_st_approx', False):
            return 'st_approx'
        return None


def freeze():
    identities = {str(path): sha256_file(path) for path in (
        Path(__file__).resolve(), OUTPUT/'SPEC.md', SNAPSHOT/'manifest.json',
        ARCHIVE.parent/'reproduce.py',
    )}
    snapshot = read_json(SNAPSHOT/'manifest.json')
    identities.update({str(SNAPSHOT/file): digest for file, digest in snapshot['hashes'].items()})
    source_run = read_json(SNAPSHOT/'context.json')['source_identity']
    for bp in (10, 20):
        folder = ARCHIVE/f'D23_slip{bp}'
        manifest = folder/'complete.json'
        record = read_json(manifest)
        if record['identity'] != source_run:
            raise ValueError('archive and replay snapshot differ')
        identities[str(manifest)] = sha256_file(manifest)
        identities.update({str(folder/file): digest for file, digest in record['hashes'].items()})
    verify_ids(identities)
    return identities


def run_account(folder, prepared, bp, identities, rules=None):
    folder.mkdir()
    costs = replace(replay.r.CostModel.load_defaults(), slippage_rate=bp/10000)
    archive_costs = read_json(ARCHIVE/f'D23_slip{bp}'/'audit.json')['costs']
    if costs.to_dict() != archive_costs:
        raise ValueError('execution costs differ from archived baseline')
    provider, _ = replay.original_provider(prepared, 'baseline', costs)
    if rules is not None:
        provider.provider._executor._executor._exit_rules = rules
    engine = replay.BudgetAuditEngine(prepared[1], 1e6, costs, valuation_field='close',
                                      corporate_actions=prepared[5], cancelled=set())
    replay.r._reset_order_counter()
    print('Running', folder.name, flush=True)
    result = engine.run(provider)
    next_day = dict(zip(prepared[7], prepared[7][1:]))
    for order in result.orders:
        if order.side == replay.r.OrderSide.SELL:
            if order.price_field != 'open' or not order.persistent or order.target_date != next_day.get(order.signal_date):
                raise ValueError(f'not a persistent next-open sell: {order}')
    replay._save_result(folder, result, provider, engine, costs, identities[str(SNAPSHOT/'manifest.json')])


def account_metrics(folder):
    curve, trades, fills, exposure = (replay.read_csv(folder/(name+'.csv')) for name in
                                      ('equity', 'trades', 'fills', 'exposures'))
    buys = fills.loc[fills.side == 'buy', 'order_id'].map(replay.r.original_order_id).nunique()
    p = trades.return_pct
    return dict(**replay.summarize_curve(curve, 2016, 2026),
                annualized_2021_on=replay.summarize_curve(curve, 2021, 2026)['annualized_return'],
                final_nav=curve.equity.iloc[-1], buys=buys, closed=len(trades), open=buys-len(trades),
                win_pct=100*(p > 0).mean(), avg_trade_pct=p.mean(), median_trade_pct=p.median(),
                avg_win_pct=p[p > 0].mean(), avg_loss_pct=p[p < 0].mean(),
                trade_p05_pct=p.quantile(.05), loss_ge_10=int((p <= -10).sum()),
                win_ge_20=int((p >= 20).sum()), avg_exposure=exposure.exposure.mean(),
                median_hold_calendar_days=trades.holding_days.median(),
                p90_hold_calendar_days=trades.holding_days.quantile(.9),
                exit_reasons=trades.exit_reason.value_counts().to_dict()), trades, curve


def report():
    metrics, annual, pairs = [], [], []
    for bp in (10, 20):
        for variant in ('D23', *VARIANTS):
            name = f'{variant}_slip{bp}'
            folder = (ARCHIVE if variant == 'D23' else OUTPUT)/name
            stats, trades, curve = account_metrics(folder)
            metrics.append(dict(variant=variant, slippage_bp=bp, **stats))
            for year in range(2016, 2027):
                stats = replay.summarize_curve(curve, year, year)
                annual.append(dict(variant=variant, slippage_bp=bp, year=year, **stats))
            if variant == 'D23':
                baseline = trades
            else:
                pair = baseline.merge(trades, on=TRADE_KEY, suffixes=('_d23', '_ma5'), validate='one_to_one')
                pair['variant'], pair['slippage_bp'] = variant, bp
                pair['delta_pct'] = pair.return_pct_ma5 - pair.return_pct_d23
                pairs.append(pair)
    pd.DataFrame(metrics).to_csv(OUTPUT/'summary.csv', index=False)
    pd.DataFrame(annual).to_csv(OUTPUT/'annual.csv', index=False)
    pd.concat(pairs, ignore_index=True).to_csv(OUTPUT/'paired_closed.csv', index=False)


def main():
    identities = freeze()
    prepared = load_prepared()
    check = OUTPUT/'parity_slip10'
    run_account(check, prepared, 10, identities)
    for file in ('fills', 'orders', 'equity', 'trades', 'exposures'):
        pd.testing.assert_frame_equal(replay.read_csv(check/(file+'.csv')),
            replay.read_csv(ARCHIVE/'D23_slip10'/(file+'.csv')), check_dtype=False, rtol=0, atol=1e-7)
    print('Baseline parity passed (five tables).', flush=True)
    eligible = prepared[2].loc[prepared[2].entry_hit, 'ts_code'].unique()
    confirmed = two_below_dates(prepared[1].loc[prepared[1].ts_code.isin(eligible),
        ['ts_code', 'trade_date', 'close', 'continuous_close', 'ma5', 'is_suspended']])
    for bp in (10, 20):
        for variant, stop in VARIANTS.items():
            run_account(OUTPUT/f'{variant}_slip{bp}', prepared, bp, identities, MA5Exit(confirmed, stop))
    verify_ids(identities)
    report()
    replay.r._write_json(OUTPUT/'source_hashes.json', {
        str(Path(path).relative_to(ROOT)): digest for path, digest in identities.items()})
    print('D58 complete: four variants, archived control, source hashes checked.', flush=True)


if __name__ == '__main__':
    main()
