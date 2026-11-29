"""D32 broad hypothesis campaign: cached features, cheap screening, real fills."""
from __future__ import annotations
import argparse
from collections import Counter
from dataclasses import asdict
from datetime import date
import gc
from pathlib import Path
import time

import numpy as np
import pandas as pd

from core.quant.analytics.metrics import compute_metrics
from core.quant.config import QuantSettings
from core.quant.contracts import OrderSide
from core.quant.data.repository import QuantRepository
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.costs import CostModel
from core.quant.research.broad_factors import build_broad_state
from core.quant.research.broad_rank import forward_labels,screen_rankings,walk_forward_scores,rank_catalog,top_metrics
from core.quant.research.broad_execution import exit_catalog,position_catalog,BroadExitRules,BroadPositionExecutor
from core.quant.research.strategy_one_d31 import _prepare,_write_json,FROZEN
from core.quant.research.strategy_one_d31_rules import ResearchExitRules,ConfirmAddExecutor
from core.quant.research.strategy_one_unlimited import _sha256
from core.quant.research.strategy_one_d19 import FIXED_EXIT_PARAMS,RegimePositionCap
from core.quant.research.strategy_one_d23 import RecentCohortPositionCap
from core.quant.research.strategy_one_d21 import portfolio_segment_metrics
from core.quant.research.strategy_one_optimization import _StrategyOneExitRules,SEGMENTS
from core.quant.research.cash_breadth_reversal_backtest import HIT_COLUMN,SCORE_COLUMN
from core.quant.research.matrix import ENGINE_BAR_COLUMNS,closed_episode_rows,event_metrics
from core.quant.research.reversal_matrix import add_signal_dates,yearly_event_rows
from core.quant.service import _SignalExecutor,_reset_order_counter

OUTPUT=Path('research/backtests/2026-10-09-d32-broad-mining')
CACHE=Path('data/quant/research_cache/d32-broad')


def select_top3(ranked,scores):
    frame=ranked.assign(rank_score=np.asarray(scores)).sort_values(['trade_date','rank_score','ts_code'],ascending=[True,False,True])
    valid=frame.entry_hit.fillna(False).astype(bool)
    ranks=frame.loc[valid].groupby('trade_date').cumcount()
    frame['entry_hit']=valid & ranks.reindex(frame.index).lt(3)
    return frame


def prepare_broad(settings,bars,ranked,calendar,metadata):
    """Content-keyed feature cache, no repeated formula calculation per trial."""
    CACHE.mkdir(parents=True,exist_ok=True)
    stamp=_sha256(Path(__file__).with_name('broad_factors.py'))[:12]+'-'+_sha256(Path(__file__).with_name('broad_rank.py'))[:12]+'-'+metadata['candidate_cache_sha256'][:12]+'-'+metadata['database_version']
    state_path=CACHE/(stamp+'-state.parquet'); panel_path=CACHE/(stamp+'-panel.parquet')
    if state_path.exists() and panel_path.exists():
        state=pd.read_parquet(state_path); panel=pd.read_parquet(panel_path)
    else:
        repo=QuantRepository(settings.db_path,read_only=True)
        try: warm=repo.load_standard_bars(date(2015,1,1),date(2015,12,31),sorted(bars.ts_code.unique()))
        finally: repo.close()
        data=pd.concat([warm[ENGINE_BAR_COLUMNS],bars[ENGINE_BAR_COLUMNS]],ignore_index=True)
        del warm
        print('[D32] calculating broad causal features',flush=True)
        broad=build_broad_state(data)
        features=[c for c in broad if c.startswith('f_')]
        panel=ranked.merge(broad[['ts_code','trade_date',*features]],on=['ts_code','trade_date'],validate='one_to_one')
        labels=forward_labels(bars,ranked[['ts_code','trade_date']],calendar)
        panel=panel.merge(labels,on=['ts_code','trade_date'],validate='one_to_one')
        state=broad.loc[broad.trade_date.ge(calendar[0]),['ts_code','trade_date','exit_bits','f_atr_pct','f_volatility20']]
        state.to_parquet(state_path,index=False); panel.to_parquet(panel_path,index=False)
        del data,broad
        gc.collect()
    panel=panel.loc[panel.entry_hit.fillna(False)].reset_index(drop=True)
    return bars.merge(state,on=['ts_code','trade_date'],validate='one_to_one'),panel,dict(state_sha256=_sha256(state_path),panel_sha256=_sha256(panel_path),cache_id=stamp)


def run_rank(panel,output):
    features=[c for c in panel if c.startswith('f_')]
    _write_json(output/'registry.json',dict(features=features,rank_trials=rank_catalog(features),
                learned_rank_trials=['wf_single','wf_ensemble','wf_ridge_win','wf_ridge_return'],
                position_trials=position_catalog(),exit_trials=exit_catalog()))
    panel.to_parquet(output/'candidate_panel.parquet',index=False)
    panel[features].notna().mean().rename('coverage').to_csv(output/'feature_coverage.csv')
    print(f'[D32] screening {len(features)} factors x 2 directions x 3 weights',flush=True)
    screen=screen_rankings(panel,features); screen.to_csv(output/'ranking_screen.csv',index=False)
    predictions,audit=walk_forward_scores(panel,features)
    predictions.to_parquet(output/'learned_scores.parquet',index=False)
    _write_json(output/'learning_audit.json',audit)
    summary=[]
    for name in ['baseline',*predictions]:
        scores=panel.rank_score if name=='baseline' else predictions[name]
        for year in sorted(pd.to_datetime(panel.trade_date).dt.year.unique()):
            if year<2021: continue
            mask=pd.to_datetime(panel.trade_date).dt.year.eq(year)
            summary.append(dict(candidate_id=name,year=int(year),**top_metrics(panel.loc[mask],scores.loc[mask])))
        mask=pd.to_datetime(panel.trade_date).dt.year.ge(2021)
        summary.append(dict(candidate_id=name,year='2021+',**top_metrics(panel.loc[mask],scores.loc[mask])))
    pd.DataFrame(summary).to_csv(output/'learned_rank_metrics.csv',index=False)
    return predictions


def run_study(output=OUTPUT,skip_rank=False,only_rank=False):
    output.mkdir(parents=True,exist_ok=True); started=time.perf_counter()
    settings=QuantSettings.from_env()
    spec,bars,ranked,_,strong,actions,benchmark,calendar,metadata=_prepare(settings)
    ranked=ranked.loc[ranked.entry_hit.fillna(False)].reset_index(drop=True)
    bars,panel,cache=prepare_broad(settings,bars,ranked,calendar,metadata)
    _write_json(output/'run_status.json',dict(status='running',stage='ranking',cache=cache))
    predictions=pd.read_parquet(output/'learned_scores.parquet') if skip_rank else run_rank(panel,output)
    if only_rank: return dict(status='rank_complete_execution_pending')
    costs=CostModel.load_defaults()
    engine=BacktestEngine(bars,1e6,costs,valuation_field='close',corporate_actions=actions)
    results=[]; yearly=[]

    def run_one(cid,selected,position=None,exit_config=None):
        print(f'[D32] {len(results)+1}: {cid} ({time.perf_counter()-started:.0f}s)',flush=True)
        hit=selected.loc[selected.entry_hit].sort_values(['trade_date','ts_code'])
        frame=hit[['ts_code','trade_date','entry_hit','rank_score']].rename(columns={'entry_hit':HIT_COLUMN,'rank_score':SCORE_COLUMN})
        states={}
        rules=(_StrategyOneExitRules(spec,frame,bars,params=FIXED_EXIT_PARAMS) if position is None and exit_config is None
               else BroadExitRules(states,exit_config) if exit_config is not None else ResearchExitRules(states,'hold20'))
        raw=_SignalExecutor(spec,frame,rules,costs)
        capped=RecentCohortPositionCap(RegimePositionCap(raw,strong),rule='any_loss')
        if position is not None:
            provider=BroadPositionExecutor(capped,states=states,raw=raw,strong_dates=strong,config=position,lot_size=costs.lot_size)
        elif exit_config is not None:
            provider=ConfirmAddExecutor(capped,states=states,raw=raw,strong_dates=strong,variant='none',split=False,lot_size=costs.lot_size)
        else: provider=capped
        _reset_order_counter(); result=engine.run(provider)
        trades=add_signal_dates(closed_episode_rows(result.fills,result.corporate_actions),result.orders,result.fills)
        metrics=dict(candidate_id=cid,**event_metrics(trades,signal_count=len(hit),buy_event_count=sum(f.side==OrderSide.BUY for f in result.fills)))
        metrics.update(compute_metrics(result.equity_curve,result.fills,decisions=result.decisions,benchmark=benchmark,corporate_actions=result.corporate_actions))
        for name,(a,b) in SEGMENTS.items(): metrics.update({name+'_'+k:v for k,v in portfolio_segment_metrics(result.equity_curve,a,b).items()})
        metrics['add_fills']=sum(f.side==OrderSide.BUY and str(f.reason).startswith('add_') for f in result.fills)
        metrics['open_positions']=sum(p.total_shares>0 for p in result.final_portfolio.positions.values())
        folder=output/cid; folder.mkdir(exist_ok=True)
        pd.DataFrame(trades).to_csv(folder/'trades.csv',index=False)
        result.equity_curve.to_csv(folder/'equity.csv',index=False)
        pd.DataFrame([asdict(f) for f in result.fills]).to_csv(folder/'fills.csv',index=False)
        pd.DataFrame([asdict(o) for o in result.orders]).to_csv(folder/'orders.csv',index=False)
        _write_json(folder/'metrics.json',metrics)
        orders={o.order_id:o for o in result.orders}
        audit=dict(rejections=result.reject_counts,exit_reasons=dict(Counter(f.reason for f in result.fills if f.side==OrderSide.SELL)),
                   next_open=all(f.trade_date>orders[f.order_id].signal_date for f in result.fills),
                   buy_lots=all(f.quantity%costs.lot_size==0 for f in result.fills if f.side==OrderSide.BUY),
                   min_cash=float(result.equity_curve.cash.min()),provider=getattr(provider,'audit',{}))
        _write_json(folder/'audit.json',audit)
        if not audit['next_open'] or not audit['buy_lots'] or audit['min_cash']<-.01: raise ValueError(f'execution audit failed: {cid}')
        results.append(metrics); yearly.extend(yearly_event_rows(cid,trades))
        pd.DataFrame(results).to_csv(output/'comparison.csv',index=False)
        pd.DataFrame(yearly).to_csv(output/'yearly.csv',index=False)
        _write_json(output/'run_status.json',dict(status='running',completed=len(results),last=cid))
        print(f'[D32] CAGR={metrics["annualized_return"]:.4f}, DD={metrics["max_drawdown"]:.4f}, win={metrics["event_win_rate"]:.4f}',flush=True)
        return metrics

    baseline=run_one('d23_baseline',ranked)
    expected=pd.read_csv(FROZEN.parent/'comparison.csv').set_index('candidate_id').loc['recent_cohort_any_loss_cap5']
    fields=['annualized_return','max_drawdown','sharpe','closed_event_count','average_event_return','event_win_rate']
    parity={k:abs(float(baseline[k])-float(expected[k]))<1e-8 for k in fields}
    _write_json(output/'baseline_parity.json',parity)
    if not all(parity.values()): raise ValueError('baseline parity failed')
    top_baseline=run_one('top3_baseline',select_top3(ranked,ranked.rank_score))
    top_expected=pd.read_csv(Path('research/backtests/2026-10-09-d31-top3-add-exit/comparison.csv')).set_index('candidate_id').loc['top3_baseline_portfolio']
    top_parity={k:abs(float(top_baseline[k])-float(top_expected[k]))<1e-8 for k in fields}
    _write_json(output/'top3_parity.json',top_parity)
    if not all(top_parity.values()): raise ValueError('top3 eligibility parity failed')
    # Predictions retain baseline scores before 2021. Evaluation separates that
    # period; the full-period headline is NOT attributed entirely to learning.
    for name in predictions:
        aligned=ranked[['ts_code','trade_date']].merge(panel[['ts_code','trade_date']].assign(score=predictions[name]),on=['ts_code','trade_date'],validate='one_to_one')
        run_one(name,select_top3(ranked,aligned.score))
    for config in position_catalog(): run_one('position_'+config['id'],ranked,position=config)
    for config in exit_catalog(): run_one('exit_'+config['id'],ranked,exit_config=config)
    summary=pd.DataFrame(results)
    frontier=[]
    for family,prefix in [('rank','wf_'),('position','position_'),('exit','exit_')]:
        group=summary.loc[summary.candidate_id.str.startswith(prefix)|summary.candidate_id.eq('d23_baseline')]
        for _,row in group.iterrows():
            dominated=((group.annualized_return>=row.annualized_return)&(group.max_drawdown<=row.max_drawdown)&
                       ((group.annualized_return>row.annualized_return)|(group.max_drawdown<row.max_drawdown))).any()
            frontier.append(dict(family=family,candidate_id=row.candidate_id,pareto=not bool(dominated)))
    pd.DataFrame(frontier).to_csv(output/'pareto.csv',index=False)
    metadata.update(status='complete',version='d32.v1',cache=cache,elapsed_seconds=time.perf_counter()-started,
                    costs=costs.to_dict(),formal_strategy='unchanged D23',
                    code_hashes={p.name:_sha256(p) for p in [Path(__file__),*[Path(__file__).with_name(n+'.py') for n in ('broad_factors','broad_rank','broad_execution')]]},
                    output_hashes={str(p.relative_to(output)):_sha256(p) for p in output.rglob('*') if p.is_file() and p.name not in {'manifest.json','run_status.json'}})
    _write_json(output/'manifest.json',metadata)
    _write_json(output/'run_status.json',dict(status='complete',completed=len(results)))
    return dict(status='complete',trials=len(results))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=OUTPUT)
    parser.add_argument('--skip-rank',action='store_true')
    parser.add_argument('--only-rank',action='store_true')
    args=parser.parse_args()
    print(run_study(args.output,args.skip_rank,args.only_rank))
