"""Six preregistered executable-label rankers, validated in the real account."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path

import pandas as pd

from core.quant.analytics.metrics import compute_metrics
from core.quant.config import QuantSettings
from core.quant.contracts import OrderSide
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.costs import CostModel
from core.quant.research.broad_audit import original_order_id
from core.quant.research.broad_review import execution_check,paired_log_returns
from core.quant.research.calendar_statistics import calendar_bootstrap,holm_adjust
from core.quant.research.cash_breadth_reversal_backtest import HIT_COLUMN,SCORE_COLUMN
from core.quant.research.executable_rank import walk_forward_executable,align_scores
from core.quant.research.matrix import closed_episode_rows,event_metrics
from core.quant.research.reversal_matrix import add_signal_dates
from core.quant.research.strategy_one_d19 import FIXED_EXIT_PARAMS,RegimePositionCap
from core.quant.research.strategy_one_d21 import portfolio_segment_metrics
from core.quant.research.strategy_one_d23 import RecentCohortPositionCap
from core.quant.research.strategy_one_d31 import _prepare,_write_json
from core.quant.research.strategy_one_d32 import select_top3,OUTPUT as D32
from core.quant.research.strategy_one_d33 import OUTPUT
from core.quant.research.strategy_one_optimization import _StrategyOneExitRules,SEGMENTS
from core.quant.research.strategy_one_unlimited import _sha256
from core.quant.service import _SignalExecutor,_reset_order_counter


def run_rank(parent=OUTPUT):
    frozen=json.loads((parent/'manifest.json').read_text(encoding='utf-8'))
    audit=json.loads((parent/'audit.json').read_text(encoding='utf-8'))
    if frozen['status']!='complete' or not audit['one_label_per_closed_trade'] or not audit['incomplete_labels_missing']:
        raise ValueError('label census has not passed')
    for name,digest in frozen['output_hashes'].items():
        if _sha256(parent/name)!=digest:raise ValueError('label artifact drift: '+name)
    labels=pd.read_parquet(parent/'labels.parquet')
    scores,learning=walk_forward_executable(labels,[c for c in labels if c.startswith('f_')])
    output=parent/'rank';output.mkdir(exist_ok=True)
    scores.to_parquet(output/'scores.parquet',index=False)
    _write_json(output/'learning_audit.json',learning)
    _write_json(output/'registry.json',dict(trials=['top3_baseline',*scores.columns],
        selection='six frozen configurations, no future performance selection',source_sha256=_sha256(parent/'labels.parquet')))
    spec,bars,ranked,_,strong,actions,benchmark,calendar,metadata=_prepare(QuantSettings.from_env())
    ranked=ranked.loc[ranked.entry_hit].copy()
    costs=CostModel.load_defaults();engine=BacktestEngine(bars,1e6,costs,valuation_field='close',corporate_actions=actions)
    rows=[];intervals=[];curves={};checks={}
    for cid in ['top3_baseline',*scores.columns]:
        prediction=labels.rank_score if cid=='top3_baseline' else scores[cid]
        top=select_top3(ranked,align_scores(ranked,labels,prediction))
        frame=top.loc[top.entry_hit,['ts_code','trade_date','entry_hit','rank_score']].rename(columns={'entry_hit':HIT_COLUMN,'rank_score':SCORE_COLUMN})
        raw=_SignalExecutor(spec,frame,_StrategyOneExitRules(spec,frame,bars,params=FIXED_EXIT_PARAMS),costs)
        provider=RecentCohortPositionCap(RegimePositionCap(raw,strong),rule='any_loss')
        _reset_order_counter();print('[D33 rank] '+cid,flush=True)
        result=engine.run(provider)
        trades=add_signal_dates(closed_episode_rows(result.fills,result.corporate_actions),result.orders,result.fills)
        metrics=dict(candidate_id=cid,**event_metrics(trades,signal_count=len(frame),buy_event_count=sum(f.side==OrderSide.BUY for f in result.fills)))
        metrics.update(compute_metrics(result.equity_curve,result.fills,decisions=result.decisions,benchmark=benchmark,corporate_actions=result.corporate_actions))
        for name,(a,b) in SEGMENTS.items():metrics.update({name+'_'+k:v for k,v in portfolio_segment_metrics(result.equity_curve,a,b).items()})
        folder=output/cid;folder.mkdir(exist_ok=True)
        pd.DataFrame(trades).to_csv(folder/'trades.csv',index=False);result.equity_curve.to_csv(folder/'equity.csv',index=False)
        pd.DataFrame([asdict(f) for f in result.fills]).to_csv(folder/'fills.csv',index=False)
        pd.DataFrame([asdict(o) for o in result.orders]).to_csv(folder/'orders.csv',index=False)
        dates={o.order_id:o.signal_date for o in result.orders}
        _write_json(folder/'audit.json',dict(next_open=all(f.trade_date>dates[original_order_id(f.order_id)] for f in result.fills),
            min_cash=float(result.equity_curve.cash.min()),buy_lots=all(f.quantity%100==0 for f in result.fills if f.side==OrderSide.BUY)))
        _write_json(folder/'metrics.json',metrics)
        checks[cid]=execution_check(folder,metrics['closed_event_count'])
        if not checks[cid]:raise ValueError('portfolio execution audit failed')
        curves[cid]=result.equity_curve
        if cid=='top3_baseline':
            expected=pd.read_csv(D32/'comparison.csv').set_index('candidate_id').loc[cid]
            fields=['annualized_return','max_drawdown','sharpe','closed_event_count','event_win_rate','average_event_return']
            parity={k:abs(metrics[k]-expected[k])<1e-8 for k in fields}
            if not all(parity.values()):raise ValueError('Top3 baseline drift')
            _write_json(output/'baseline_parity.json',parity)
        else:
            delta=paired_log_returns(curves[cid],curves['top3_baseline'])
            for period,lo,hi in [('full',2016,2026),('2021-2024',2021,2024),('2025-2026',2025,2026)]:
                part=delta.loc[(delta.index.year>=lo)&(delta.index.year<=hi)]
                intervals.append(dict(candidate_id=cid,period=period,**calendar_bootstrap(part,part.index)))
        rows.append(metrics);pd.DataFrame(rows).to_csv(output/'comparison.csv',index=False)
        print(f"CAGR={metrics['annualized_return']:.4f} DD={metrics['max_drawdown']:.4f} win={metrics['event_win_rate']:.4f}",flush=True)
    for row,p in zip(intervals,holm_adjust([r['p_centered'] for r in intervals])):row['holm_p']=p
    pd.DataFrame(intervals).to_csv(output/'portfolio_intervals.csv',index=False)
    metadata.update(status='complete',trials=len(rows),execution_checks=checks,costs=costs.to_dict(),
        label_input_sha256=_sha256(parent/'labels.parquet'),formal_strategy='unchanged D23',
        code_hashes={p.name:_sha256(p) for p in [Path(__file__),Path(__file__).with_name('executable_rank.py')]},
        output_hashes={str(p.relative_to(output)):_sha256(p) for p in output.rglob('*') if p.is_file() and p.name!='manifest.json'})
    _write_json(output/'manifest.json',metadata)
    return dict(status='complete',trials=len(rows))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--parent',type=Path,default=OUTPUT)
    args=parser.parse_args();print(run_rank(args.parent))
