"""Reconstruct label links and independently verify D33 archived ledgers."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from core.quant.research.broad_review import execution_check
from core.quant.research.calendar_statistics import calendar_bootstrap,holm_adjust
from core.quant.research.executable_labels import attach_executable_labels
from core.quant.research.strategy_one_d31 import _write_json
from core.quant.research.strategy_one_d32 import OUTPUT as D32
from core.quant.research.strategy_one_d33 import OUTPUT
from core.quant.research.strategy_one_unlimited import _sha256


def verify_hashes(folder):
    manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
    if manifest['status']!='complete':raise ValueError('incomplete artifacts')
    checks={name:_sha256(folder/name)==value for name,value in manifest['output_hashes'].items()}
    code={name:_sha256(Path(__file__).with_name(name))==value for name,value in manifest['code_hashes'].items()}
    if not all(checks.values()) or not all(code.values()):raise ValueError('D33 hash audit failed')
    return manifest,dict(artifacts=len(checks),code=code)


def review(parent=OUTPUT):
    manifest,hashes=verify_hashes(parent)
    if _sha256(D32/'candidate_panel.parquet')!=manifest['candidate_panel_sha256']:
        raise ValueError('candidate input hash drift')
    labels=pd.read_parquet(parent/'labels.parquet')
    rebuilt=attach_executable_labels(pd.read_parquet(D32/'candidate_panel.parquet'),
        pd.read_csv(parent/'trades.csv'),pd.read_csv(parent/'orders.csv'),pd.read_csv(parent/'fills.csv'))
    pd.testing.assert_frame_equal(labels,rebuilt,check_dtype=False)
    summary=json.loads((parent/'summary.json').read_text(encoding='utf-8'))
    passed=execution_check(parent,summary['closed_event_count'])
    if not passed:raise ValueError('event ledger verification failed')
    output=dict(status='passed',candidate_count=len(labels),labels_reconstructed=True,
        event_execution=passed,event_hashes=hashes,review_code_sha256=_sha256(Path(__file__)))
    if (parent/'rank'/'manifest.json').exists():
        ranked,rank_hashes=verify_hashes(parent/'rank')
        if _sha256(parent/'labels.parquet')!=ranked['label_input_sha256']:
            raise ValueError('ranking label input drift')
        rows=pd.read_csv(parent/'rank'/'comparison.csv')
        checks={r.candidate_id:execution_check(parent/'rank'/r.candidate_id,r.closed_event_count) for r in rows.itertuples()}
        learning=json.loads((parent/'rank'/'learning_audit.json').read_text(encoding='utf-8'))
        past=all(pd.Timestamp(row['max_label_date'])<pd.Timestamp(f"{row['test_year']}-01-01") for row in learning)
        if not all(checks.values()) or not past:raise ValueError('rank ledger/time audit failed')
        baseline=pd.read_csv(parent/'rank'/'top3_baseline'/'equity.csv')
        pd.testing.assert_frame_equal(baseline,pd.read_csv(D32/'top3_baseline'/'equity.csv'))
        earlier=baseline.loc[pd.to_datetime(baseline.trade_date).dt.year.lt(2021)]
        for cid in rows.candidate_id:
            curve=pd.read_csv(parent/'rank'/cid/'equity.csv')
            pd.testing.assert_frame_equal(earlier,curve.loc[pd.to_datetime(curve.trade_date).dt.year.lt(2021)])
        def daily_wins(cid):
            trades=pd.read_csv(parent/'rank'/cid/'trades.csv')
            trades['day']=pd.to_datetime(trades.signal_date)
            return trades.assign(win=trades.net_pnl.gt(0)).groupby('day').win.mean()
        win_base=daily_wins('top3_baseline');intervals=[]
        calendar=pd.DatetimeIndex(pd.to_datetime(baseline.trade_date)).drop_duplicates()
        for cid in rows.candidate_id:
            if cid=='top3_baseline':continue
            delta=(daily_wins(cid)-win_base).dropna()
            for period,lo,hi in [('2021-2024',2021,2024),('2025-2026',2025,2026),('2021+',2021,2026)]:
                part=delta.loc[(delta.index.year>=lo)&(delta.index.year<=hi)]
                cal=calendar[(calendar.year>=lo)&(calendar.year<=hi)]
                intervals.append(dict(candidate_id=cid,period=period,statistic='paired_date_win',
                    **calendar_bootstrap(part,cal)))
        combined=pd.concat([pd.DataFrame(intervals),pd.read_csv(parent/'rank'/'portfolio_intervals.csv').assign(statistic='daily_log_return')],ignore_index=True)
        combined['joint_holm_p']=holm_adjust(combined.p_centered)
        combined.to_csv(parent/'combined_intervals.csv',index=False)
        output.update(rank_hashes=rank_hashes,rank_execution=checks,training_labels_past=past,
                      top3_equity_control=True,pre2021_equity_controls=True,
                      combined_test_count=len(combined),
                      win_interval_note='Date means on shared realized-entry dates, not the aggregate episode win rate or causal attribution.')
    _write_json(parent/'independent_review.json',output)
    return output


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--parent',type=Path,default=OUTPUT)
    args=parser.parse_args();print(review(args.parent))
