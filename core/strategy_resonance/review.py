"""Read-only economic audit and pre-registered support/balance/promotion gates."""
import json
import math

import numpy as np
import pandas as pd

from core.quant.engine.costs import CostModel
from core.strategy_resonance.inputs import OUTPUT, SNAPSHOT, read_json, verify_ids
from core.strategy_resonance.labels import HYPOTHESES
from core.strategy_resonance.analysis import FEATURES
from core.strategy_two.inputs import _write_json, sha256_file


def run():
    root = OUTPUT/'events-v1'
    m = read_json(root/'manifest.json')
    assert m['status'] == 'complete'
    verify_ids(m['source_identities'])
    for p, h in m['artifacts'].items():
        assert sha256_file(root/p) == h, p
    events = pd.read_parquet(root/'all_events_labeled.parquet')
    events.signal_date = pd.to_datetime(events.signal_date).dt.date
    attempts = pd.read_parquet(root/'event_attempts.parquet')
    assert len(attempts) == 108064 and not attempts.duplicated(['ts_code', 'signal_date', 'slippage_bp']).any()
    bars = pd.read_parquet(SNAPSHOT/'bars.parquet', columns=['ts_code', 'trade_date', 'open'])
    bars.trade_date = pd.to_datetime(bars.trade_date).dt.date
    opens = dict(zip(zip(bars.ts_code, bars.trade_date), bars.open))
    checked = fills_checked = 0
    for event in events.to_dict('records'):
        if event['status'] == 'rejected':
            assert not len(event['fills']) and pd.isna(event['entry_date'])
            continue
        costs = CostModel.from_dict({**CostModel.load_defaults().to_dict(), 'slippage_rate': event['slippage_bp']/10000})
        debit = proceeds = 0.
        for f in event['fills']:
            day = pd.Timestamp(f['trade_date']).date()
            assert day > event['signal_date']
            price = costs.fill_price(f['side'], opens[(event['ts_code'], day)])
            fee = costs.costs(f['side'], price, f['quantity'])
            assert abs(price-f['price']) < 1e-8
            for name in ('commission', 'stamp_duty', 'transfer_fee'):
                assert abs(getattr(fee, name)-f[name]) < 1e-8
            if f['side'] == 'buy':
                assert f['quantity'] % 100 == 0
                debit += f['quantity']*price+fee.total
            else:
                proceeds += f['quantity']*price-fee.total
            fills_checked += 1
        assert abs(debit-event['buy_debit']) < 1e-6
        if event['status'] == 'closed':
            assert event['remaining_shares'] == 0
            assert abs((proceeds+event['cash_dividends']-debit)/debit-event['net_return']) < 1e-10
            assert pd.Timestamp(event['exit_date']) > pd.Timestamp(event['exit_signal_date'])
        checked += 1
    annual, checks, balances = [], {}, []
    comp = pd.read_csv(root/'comparisons.csv')
    for h in HYPOTHESES:
        gates = {}
        for bp in (10, 20):
            group = events.loc[events.slippage_bp.eq(bp)]
            closed = group.loc[group.status.eq('closed')]
            a, b = (closed.loc[closed[h].eq(flag).fillna(False)] for flag in (True, False))
            gates[f'{bp}_support'] = bool(len(a)>=200 and len(b)>=200 and a.signal_date.nunique()>=60 and b.signal_date.nunique()>=60)
            years_a = set(pd.to_datetime(a.signal_date).dt.year)-{2026}
            years_b = set(pd.to_datetime(b.signal_date).dt.year)-{2026}
            gates[f'{bp}_four_years'] = len(years_a)>=4 and len(years_b)>=4
            delta_mean = a.net_return.mean()-b.net_return.mean()
            delta_win = a.net_return.gt(0).mean()-b.net_return.gt(0).mean()
            gates[f'{bp}_direction'] = bool(delta_mean>0 and delta_win>0)
            if bp == 20:
                gates['effect_size'] = bool(delta_mean>=.003 and delta_win>=.02)
            gates[f'{bp}_without_max_winner'] = bool(a.net_return.drop(a.net_return.idxmax()).mean()>b.net_return.mean()) if len(a)>1 else False
            positive = 0
            for year in range(2016, 2027):
                aa = a.loc[pd.to_datetime(a.signal_date).dt.year.eq(year)]
                bb = b.loc[pd.to_datetime(b.signal_date).dt.year.eq(year)]
                difference = aa.net_return.mean()-bb.net_return.mean()
                positive += int(year<2026 and difference>0)
                annual.append(dict(hypothesis=h, slippage_bp=bp, year=year,
                    true_closed=len(aa), false_closed=len(bb), true_mean=aa.net_return.mean(),
                    false_mean=bb.net_return.mean(), mean_difference=difference))
            gates[f'{bp}_four_positive_years'] = positive>=4
            paired = pd.read_csv(root/f'paired-{h}-{bp}.csv')
            controls = pd.read_parquet(root/f'controls-{h}-{bp}.parquet')
            controls.signal_date = pd.to_datetime(controls.signal_date).dt.date
            evaluated = {(r.target_code, pd.Timestamp(r.signal_date).date()) for r in paired.itertuples()}
            lookup = group.set_index(['ts_code', 'signal_date'])
            smds = []
            for feature in FEATURES:
                av, bv = [], []
                for (code, day), c in controls.groupby(['target_code', 'signal_date']):
                    if (code, day) not in evaluated:
                        continue
                    av.append(lookup.loc[(code, day), feature])
                    bv.append(float(np.dot(c.weight, lookup.loc[[(s, day) for s in c.control_code], feature])))
                pooled = math.sqrt((np.var(av)+np.var(bv))/2) if len(av)>1 else 0.
                smd = abs(np.mean(av)-np.mean(bv))/pooled if pooled>0 else np.inf
                smds.append(smd)
                balances.append(dict(hypothesis=h, slippage_bp=bp, feature=feature, smd=smd))
            gates[f'{bp}_matching_coverage'] = bool(len(a)>0 and len(paired)/len(a)>=.8)
            gates[f'{bp}_matching_dates'] = paired.signal_date.nunique()>=30
            gates[f'{bp}_balance'] = all(s<=.2 for s in smds)
            rows = comp.loc[comp.hypothesis.eq(h) & comp.slippage_bp.eq(bp)]
            gates[f'{bp}_two_corrected_positive'] = bool(len(rows)==2 and rows.low.gt(0).all() and rows.holm40.lt(.05).all())
        checks[h] = dict(candidate_pass=all(gates.values()), gates={k:bool(v) for k,v in gates.items()})
    pd.DataFrame(annual).to_csv(OUTPUT/'annual-resonance.csv', index=False)
    pd.DataFrame(balances).to_csv(OUTPUT/'matching-balance.csv', index=False)
    _write_json(OUTPUT/'candidate-checks.json', checks)
    _write_json(OUTPUT/'EVENT-LEDGER-VALIDATION.json', dict(status='passed', events=len(events),
        filled_events_checked=checked, fills_checked=fills_checked, run_manifest_sha256=sha256_file(root/'manifest.json'),
        verifier_sha256=sha256_file(__file__), limits='Cash/price/fee/return audit; not an independent replay of every stop and corporate-action entitlement.'))
    print(json.dumps(dict(events=len(events), fills_checked=fills_checked,
                         candidates=[h for h,c in checks.items() if c['candidate_pass']]), ensure_ascii=False), flush=True)


if __name__ == '__main__':
    run()
