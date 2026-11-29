"""D49 independent calibration/ledger/budget/period/inference and archive review."""
from pathlib import Path
import argparse
import json
import xml.etree.ElementTree as ET
import numpy as np
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.engine.costs import CostModel
from core.quant.research.budgeted_add_review import validate_ledger,validate_budget
from core.quant.research.execution_budget_review import validate_orders,validate_intervals,verify_archive
from core.quant.research.strategy_one_d47_audit import verify_manifest
from core.quant.research.strategy_one_d49 import OUTPUT,D46,D48,MODES,account_path,read_json


def validate_calibration(table,additions,original):
    base = original.copy(); base.trade_date = pd.to_datetime(base.trade_date)
    for row in table.itertuples():
        add = additions[row.policy].copy(); add.trade_date = pd.to_datetime(add.trade_date)
        a = add.loc[add.trade_date.ge('2016-01-01') & add.trade_date.lt(f'{row.year}-01-01')].sort_values('trade_date')
        b = base.loc[base.trade_date.ge('2016-01-01') & base.trade_date.lt(f'{row.year}-01-01')].sort_values('trade_date')
        if not a.trade_date.reset_index(drop=True).equals(b.trade_date.reset_index(drop=True)):
            raise ValueError('calibration calendar')
        if (row.training_first != str(a.trade_date.min().date()) or row.training_last != str(a.trade_date.max().date())
                or row.observations != len(a)):
            raise ValueError('calibration cutoff/observations')
        expected = max(.05,min(.10,.10*float(a.exposure.sum())/float(b.exposure.sum())))
        if not np.allclose([row.weight,row.past_add_exposure,row.past_original_exposure],
                [expected,a.exposure.mean(),b.exposure.mean()],rtol=0,atol=1e-12):
            raise ValueError('calibration annual weight')
    return len(table)


def validate_targets(orders,context,quotes,weights,lot):
    context = context.copy(); context.trade_date = context.trade_date.map(str)
    quotes = quotes.copy(); quotes.trade_date = quotes.trade_date.map(str)
    snapshots = context.set_index('trade_date'); quote = quotes.set_index(['trade_date','ts_code'])
    for row in context.itertuples():
        year = int(row.trade_date[:4]); expected = .05 if year < 2021 else weights[year]
        if abs(row.weight-expected) > 1e-12:
            raise ValueError('daily annual weight')
    checked = 0
    for row in orders.loc[orders.side.eq('buy')].itertuples():
        day = str(row.signal_date); snapshot = snapshots.loc[day]
        expected = int(snapshot.raw_sizing_nav*snapshot.weight/float(quote.loc[(day,row.ts_code),'close'])/lot)*lot
        if row.quantity != expected:
            raise ValueError('annual target quantity')
        checked += 1
    return checked


def validate_warmup(curve,old10,peer,bp):
    if bp not in [10,20]:
        raise ValueError('unsupported warmup cost')
    reference = old10 if bp==10 else peer
    def prefix(frame):
        return frame.loc[pd.to_datetime(frame.trade_date).dt.year.lt(2021)].reset_index(drop=True)
    pd.testing.assert_frame_equal(prefix(curve),prefix(reference),check_dtype=False,rtol=0,atol=1e-7)


def independent_period(curve,lo,hi):
    dates = pd.to_datetime(curve.trade_date)
    indices = [i for i,day in enumerate(dates) if lo <= day.year <= hi]
    values = curve.equity.iloc[indices[0]-1:indices[-1]+1].to_numpy(float)
    returns = values[1:]/values[:-1]-1
    high = values[0]; dd = 0.
    for value in values:
        high = max(high,value); dd = max(dd,1-value/high)
    annual = float((values[-1]/values[0])**(252/len(returns))-1)
    return dict(annualized_return=annual,max_drawdown=dd,total_return=values[-1]/values[0]-1,
        calmar=annual/dd if dd else np.nan,annualized_volatility=np.std(returns,ddof=1)*np.sqrt(252),
        expected_shortfall5=sum(sorted(returns)[:int(np.ceil(len(returns)/20))])/int(np.ceil(len(returns)/20)),return_days=len(returns))


def review_gates(table,intervals,saved):
    indexed = table.set_index(['candidate_id','period'])
    for mode in ['fixed5','ma_cross']:
        checks = {}
        for bp in [10,20]:
            name,ref = f'{mode}_slip{bp}',f'match_{mode}_slip{bp}'
            for period in ['full','2021-2024','2025-2026']:
                a,b = indexed.loc[(name,period)],indexed.loc[(ref,period)]
                checks[f'{bp}_{period}_exposure_within2pp'] = abs(a.average_exposure-b.average_exposure)<=.02
                checks[f'{bp}_{period}_return_higher05pp'] = a.annualized_return-b.annualized_return>=.005-1e-14
                checks[f'{bp}_{period}_drawdown_within05pp'] = a.max_drawdown-b.max_drawdown<=.005+1e-14
            a,b = indexed.loc[(name,'full')],indexed.loc[(ref,'full')]
            x = intervals.loc[intervals.candidate_id.eq(name)&intervals.reference.eq(ref)&intervals.period.eq('full')].iloc[0]
            checks.update({f'{bp}_at_least50_adds':a.actual_adds>=50,f'{bp}_calmar_not_worse':a.calmar>=b.calmar,
                f'{bp}_downside_tail_not_worse':a.expected_shortfall5>=b.expected_shortfall5,
                f'{bp}_statistical_support':x.lower>0 and x.holm_p<.05})
        if dict(saved[mode]['checks']) != {k:bool(v) for k,v in checks.items()}:
            raise ValueError('preregistered gate values')
        if saved[mode]['observation_candidate'] != all(checks.values()) or saved[mode]['formal_upgrade']:
            raise ValueError('preregistered gate decision')


def review():
    if (OUTPUT/'manifest.json').exists():
        print('[D49] archive verified',verify_archive(OUTPUT)); return
    registry = read_json(OUTPUT/'trial_registry.json')
    for group in ['code','sources','dependencies']:
        for path,digest in registry[group].items():
            if r._sha256(Path(path)) != digest:
                raise ValueError('D49 source drift: '+path)
    if r._sha256(OUTPUT/'SPEC.md') != registry['spec'] or r._sha256(OUTPUT/'annual_weights.csv') != registry['annual_weights_sha256']:
        raise ValueError('D49 spec/calibration identity')
    proofs = dict(d46=verify_manifest(D46),d48=verify_archive(D48))
    calibration = pd.read_csv(OUTPUT/'annual_weights.csv')
    additions = {'match_'+m:pd.read_csv(D46/('d23_half_'+m)/'exposures.csv') for m in ['fixed5','ma_cross']}
    calibrated = validate_calibration(calibration,additions,pd.read_csv(D46/'d23_full10/exposures.csv'))
    quotes = pd.read_parquet(OUTPUT/'audit_quotes.parquet')
    summary = pd.read_csv(OUTPUT/'comparison.csv'); checks,curves,capital = {},{},[]
    strong = set(read_json(OUTPUT/'strong_dates.json'))
    for name in registry['trials']:
        folder = OUTPUT/name; marker = read_json(folder/'complete.json')
        if marker['identity'] != registry['identity']:
            raise ValueError('D49 account identity')
        for file,digest in marker['hashes'].items():
            if r._sha256(folder/file) != digest:
                raise ValueError('D49 account drift')
        path = account_path(name)
        if (folder/'source.json').exists():
            for file,digest in read_json(folder/'source.json')['files'].items():
                if r._sha256(path/file) != digest:
                    raise ValueError('reused account drift')
        read = lambda file:pd.read_csv(path/(file+'.csv'))
        fills,orders,curve,trades,exp = [read(f) for f in ['fills','orders','equity','trades','exposures']]
        costs = CostModel.from_dict(read_json(path/'audit.json')['costs'])
        codes = set(orders.ts_code)|set(fills.ts_code)
        part = quotes.loc[quotes.ts_code.isin(codes)]
        is_add = name.startswith(('fixed5_','ma_cross_'))
        samples = pd.read_parquet(path/'samples.parquet') if is_add else pd.DataFrame()
        check = dict(ledger=validate_ledger(fills,read('corporate_actions'),samples,curve,part,costs,trades))
        if is_add:
            check['budget'] = validate_budget(samples,read('requests'),orders,curve,part,costs,'half_'+name.split('_slip')[0],strong)
        if name.startswith('match_'):
            policy = name.split('_slip')[0]
            weights = dict(zip(calibration.loc[calibration.policy.eq(policy)].year,calibration.loc[calibration.policy.eq(policy)].weight))
            context = read('context')
            check['sized_orders'] = validate_targets(orders,context,part,weights,costs.lot_size)
            check['orders'] = validate_orders(read('budget_requests'),read('batches'),read('source_orders'),orders,read('attempts'),curve,part,costs,'baseline')
            old = pd.read_csv(D46/'d23_half_none/equity.csv')
            peer_name = ('match_ma_cross' if policy=='match_fixed5' else 'match_fixed5')+'_slip20'
            validate_warmup(curve,old,pd.read_csv(account_path(peer_name)/'equity.csv'),round(costs.slippage_rate*10000))
            exp = exp.merge(context[['trade_date','cost_value']],on='trade_date',validate='one_to_one')
        for row in summary.loc[summary.candidate_id.eq(name)].itertuples():
            lo,hi = {'full':(2021,2026),'2021-2024':(2021,2024),'2025-2026':(2025,2026)}[row.period]
            rebuilt = independent_period(curve,lo,hi)
            for field,value in rebuilt.items():
                if not np.isclose(value,getattr(row,field),rtol=0,atol=1e-10,equal_nan=True):
                    raise ValueError('D49 period metric: '+field)
            selected = exp.loc[pd.to_datetime(exp.trade_date).dt.year.between(lo,hi)]
            if abs(selected.exposure.mean()-row.average_exposure)>1e-10:
                raise ValueError('D49 exposure metric')
            capital.append(dict(candidate_id=name,period=row.period,average_exposure=float(selected.exposure.mean()),
                market_value_days=float(selected.market_value.sum()),cost_value_days=float(selected.cost_value.sum()) if 'cost_value' in selected else np.nan))
        # Include the last pre-2021 close as the base of the primary daily-return series.
        idx = np.flatnonzero(pd.to_datetime(curve.trade_date).dt.year.ge(2021))
        curves[name] = curve.iloc[idx[0]-1:].reset_index(drop=True)
        checks[name] = check
        print('[D49 review]',name,check['ledger'],flush=True)
    intervals = pd.read_csv(OUTPUT/'intervals.csv')
    count = validate_intervals(intervals,curves)
    review_gates(summary,intervals,read_json(OUTPUT/'observation_gates.json'))
    pd.DataFrame(capital).to_csv(OUTPUT/'capital_diagnostics.csv',index=False)
    r._write_json(OUTPUT/'independent_review.json',dict(status='passed',accounts=checks,calibrated_years=calibrated,
        independently_rebuilt_intervals=count,prior_archives=proofs,review_code_sha256=r._sha256(Path(__file__)),
        limitations=['historical replay, not new OOS','annual calibration does not guarantee exact realised exposure',
            'different inherited pre-2021 positions and capital paths','free cash checked separately from economic receivables']))


def seal_archive():
    if (OUTPUT/'manifest.json').exists():
        print('[D49] archive verified',verify_archive(OUTPUT)); return
    reviewed = read_json(OUTPUT/'independent_review.json'); registry = read_json(OUTPUT/'trial_registry.json')
    if reviewed['status']!='passed' or len(reviewed['accounts'])!=10 or reviewed['independently_rebuilt_intervals']!=18:
        raise ValueError('D49 review incomplete')
    if r._sha256(Path(__file__)) != reviewed['review_code_sha256']:
        raise ValueError('D49 review changed after checks')
    suites = list(ET.parse(OUTPUT/'regression.xml').getroot().iter('testsuite'))
    if not suites or any(int(s.get('failures',0))+int(s.get('errors',0)) for s in suites):
        raise ValueError('D49 regression failed')
    report = Path('docs/quant/strategies/strategy-01-double5-cash-value-breadth/exposure-matched-add-findings-2026-10-18.md')
    if not report.exists() or not (OUTPUT/'README.md').exists():
        raise ValueError('D49 reports incomplete')
    sources = dict(registry['sources'],**registry['dependencies'])
    for file in [report,Path('tests/quant/research/test_exposure_matched_add.py'),
            Path('core/quant/research/budgeted_add.py'),Path('core/quant/research/budgeted_add_review.py'),
            Path('core/quant/research/execution_budget.py'),Path('core/quant/research/execution_budget_review.py'),Path('core/quant/engine/broker.py')]:
        sources[str(file)] = r._sha256(file)
    for name in registry['trials']:
        pointer = OUTPUT/name/'source.json'
        if pointer.exists():
            path = account_path(name)
            for file in path.iterdir():
                if file.is_file():
                    sources[str(file)] = r._sha256(file)
    code = dict(registry['code']); code[str(Path(__file__))] = r._sha256(Path(__file__))
    any_candidate = any(x['observation_candidate'] for x in read_json(OUTPUT/'observation_gates.json').values())
    r._write_json(OUTPUT/'manifest.json',dict(status='retrospective_candidate_not_promoted' if any_candidate else 'completed_no_upgrade',formal_strategy='unchanged D23/v3',
        identity=registry['identity'],output_hashes={p.relative_to(OUTPUT).as_posix():r._sha256(p) for p in OUTPUT.rglob('*')
            if p.is_file() and p.name!='manifest.json'},source_hashes=sources,code_hashes=code,
        regression_tests=sum(int(s.get('tests',0)) for s in suites),new_accounts=6,reused_accounts=4))
    print('[D49] sealed',verify_archive(OUTPUT),flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(); parser.add_argument('--seal',action='store_true')
    seal_archive() if parser.parse_args().seal else review()
