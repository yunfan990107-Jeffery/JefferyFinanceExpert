"""Generate auditable executable labels; no production model or rule changes."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
from pathlib import Path
import time

import pandas as pd

from core.quant.config import QuantSettings
from core.quant.contracts import OrderSide
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.costs import CostModel
from core.quant.research.broad_audit import original_order_id
from core.quant.research.cash_breadth_reversal_backtest import HIT_COLUMN,SCORE_COLUMN
from core.quant.research.executable_labels import attach_executable_labels,executable_train
from core.quant.research.matrix import research_mode,closed_episode_rows,event_metrics
from core.quant.research.reversal_matrix import add_signal_dates
from core.quant.research.strategy_one_d19 import FIXED_EXIT_PARAMS
from core.quant.research.strategy_one_d31 import _prepare,_write_json
from core.quant.research.strategy_one_d32 import OUTPUT as D32
from core.quant.research.strategy_one_optimization import _StrategyOneExitRules
from core.quant.research.strategy_one_unlimited import _sha256
from core.quant.service import _SignalExecutor,_reset_order_counter

OUTPUT=Path('research/backtests/2026-10-10-d33-executable-labels')


def run_study(output=OUTPUT):
    output.mkdir(parents=True,exist_ok=True)
    started=time.perf_counter()
    panel=pd.read_parquet(D32/'candidate_panel.parquet')
    spec,bars,ranked,_,_,actions,_,calendar,metadata=_prepare(QuantSettings.from_env())
    ranked=ranked.loc[ranked.entry_hit].copy()
    keys=['ts_code','trade_date']
    if set(map(tuple,ranked[keys].to_numpy()))!=set(map(tuple,panel[keys].to_numpy())):
        raise ValueError('D32 candidate universe differs from current frozen input')
    frame=ranked[keys+['entry_hit','rank_score']].rename(columns={'entry_hit':HIT_COLUMN,'rank_score':SCORE_COLUMN})
    mode=research_mode('event');costs=CostModel.load_defaults()
    rules=_StrategyOneExitRules(spec,frame,bars,params=FIXED_EXIT_PARAMS)
    executor=_SignalExecutor(spec,frame,rules,costs,ignore_position_limit=True,fixed_entry_notional=mode.fixed_entry_notional)
    _reset_order_counter()
    print('[D33] production-engine sequential episode census',flush=True)
    result=BacktestEngine(bars,mode.initial_capital,costs,valuation_field='close',corporate_actions=actions).run(executor)
    trades=pd.DataFrame(add_signal_dates(closed_episode_rows(result.fills,result.corporate_actions),result.orders,result.fills))
    orders=pd.DataFrame([asdict(order) for order in result.orders])
    fills=pd.DataFrame([asdict(fill) for fill in result.fills])
    labels=attach_executable_labels(panel,trades,orders,fills)
    dates={o.order_id:o.signal_date for o in result.orders}
    audits=dict(next_open=all(f.trade_date>dates[original_order_id(f.order_id)] for f in result.fills),
        buy_lots=all(f.quantity%costs.lot_size==0 for f in result.fills if f.side==OrderSide.BUY),
        min_cash=float(result.equity_curve.cash.min()),
        candidate_count=len(labels),closed_labels=int(labels.label_status.eq('closed').sum()),
        closed_trades=len(trades),one_label_per_closed_trade=labels.label_status.eq('closed').sum()==len(trades),
        unknown_orders=labels.label_status.eq('no_order').sum(),
        incomplete_labels_missing=labels.loc[labels.label_status.ne('closed'),'label_net_return'].isna().all())
    if not audits['next_open'] or not audits['buy_lots'] or audits['min_cash']<0 or not audits['one_label_per_closed_trade'] or not audits['incomplete_labels_missing']:
        raise ValueError('executable label audit failed')
    shared=labels.loc[labels.label_status.eq('closed') & labels.proxy_label.notna() & labels.proxy_entered].copy()
    shared['return_delta']=shared.label_net_return-shared.proxy_label
    comparison=dict(paired=len(shared),same_win_fraction=float(shared.label_net_return.gt(0).eq(shared.proxy_label.gt(0)).mean()),
        executable_win=float(shared.label_net_return.gt(0).mean()),proxy_win=float(shared.proxy_label.gt(0).mean()),
        executable_mean=float(shared.label_net_return.mean()),proxy_mean=float(shared.proxy_label.mean()),
        mean_delta=float(shared.return_delta.mean()),
        note='Same initiating candidates only; proxy fixed-hold versus actual stop/cost/action ledger. Not portfolio alpha.')
    yearly=[]
    for year in range(2021,2027):
        train=executable_train(labels,pd.Timestamp(f'{year}-01-01'))
        yearly.append(dict(test_year=year,training_episodes=len(train),max_label_date=str(train.label_date.max().date()) if len(train) else None))
    summary=event_metrics(trades.to_dict('records'),signal_count=len(panel),buy_event_count=sum(f.side==OrderSide.BUY for f in result.fills))
    summary.update(status_counts=labels.label_status.value_counts().to_dict(),open_positions=sum(p.total_shares>0 for p in result.final_portfolio.positions.values()),
        rejected_orders=result.reject_counts,exit_reasons=dict(Counter(trades.exit_reason)),
        fixed_notional=mode.fixed_entry_notional,initial_capital=mode.initial_capital,
        warning='Event-account capital is artificial; do not report its CAGR as an investment strategy return.')
    for name,data in [('trades',trades),('orders',orders),('fills',fills),('equity',result.equity_curve)]:
        data.to_csv(output/(name+'.csv'),index=False)
    labels.to_parquet(output/'labels.parquet',index=False)
    shared[keys+['label_net_return','proxy_label','return_delta']].to_csv(output/'paired_labels.csv',index=False)
    _write_json(output/'audit.json',audits);_write_json(output/'summary.json',summary)
    _write_json(output/'proxy_comparison.json',comparison);_write_json(output/'training_availability.json',yearly)
    metadata.update(status='complete',version='d33.labels.v1',elapsed_seconds=time.perf_counter()-started,costs=costs.to_dict(),
        candidate_panel_sha256=_sha256(D32/'candidate_panel.parquet'),formal_strategy='unchanged D23',
        code_hashes={p.name:_sha256(p) for p in [Path(__file__),Path(__file__).with_name('executable_labels.py')]},
        output_hashes={p.name:_sha256(p) for p in output.iterdir() if p.is_file() and p.name!='manifest.json'})
    _write_json(output/'manifest.json',metadata)
    print(dict(status='complete',summary=summary,proxy_comparison=comparison),flush=True)
    return summary


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=OUTPUT)
    args=parser.parse_args();run_study(args.output)
