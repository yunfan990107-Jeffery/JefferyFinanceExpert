"""Discovery-only shortlist and partial blending, with executable Top3 replay."""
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
from core.quant.research.broad_rank import rank_scores
from core.quant.research.broad_audit import original_order_id
from core.quant.research.broad_execution import BroadExitRules
from core.quant.research.strategy_one_d19 import FIXED_EXIT_PARAMS,RegimePositionCap
from core.quant.research.strategy_one_d21 import portfolio_segment_metrics
from core.quant.research.strategy_one_d23 import RecentCohortPositionCap
from core.quant.research.strategy_one_d31 import _prepare,_write_json
from core.quant.research.strategy_one_d32 import OUTPUT,select_top3,prepare_broad
from core.quant.research.strategy_one_d31_rules import ConfirmAddExecutor
from core.quant.research.strategy_one_unlimited import _sha256
from core.quant.research.strategy_one_optimization import _StrategyOneExitRules,SEGMENTS
from core.quant.research.cash_breadth_reversal_backtest import HIT_COLUMN,SCORE_COLUMN
from core.quant.research.matrix import closed_episode_rows,event_metrics
from core.quant.research.reversal_matrix import add_signal_dates,yearly_event_rows
from core.quant.service import _SignalExecutor,_reset_order_counter


def family(feature):
    for prefixes,name in [
        (('f_return',),'momentum'),(('f_slope','f_distance'),'ma'),
        (('f_position',),'position'),(('f_volume','f_up_'),'activity'),
        (('f_signed','f_cmf','f_obv','f_price_volume'),'flow'),
        (('f_atr','f_volatility','f_downside','f_compression','f_illiquidity'),'risk'),
        (('f_rsi','f_macd','f_kdj'),'oscillator'),
        (('f_breakout','f_pullback','f_efficiency','f_amplitude'),'structure')]:
        if feature.startswith(prefixes): return name
    return 'candle'


def discovery_shortlist(screen):
    train=screen.loc[screen.period.eq('2016-2020')]
    base=train.loc[train.candidate_id.eq('baseline')].iloc[0]
    eligible=train.loc[train.mean_return.ge(base.mean_return)&train.win_rate.ge(base.win_rate)
                       &train.entered.ge(base.entered*.9)&train.candidate_id.ne('baseline')]
    chosen=[]; families=set()
    for _,row in eligible.sort_values(['mean_daily_win','opportunity_mean','candidate_id'],ascending=[False,False,True]).iterrows():
        feature,direction,weight=row.candidate_id.split(':')
        group=family(feature)
        if group in families: continue
        families.add(group)
        chosen.append(dict(id=row.candidate_id,feature=feature,direction=int(direction),weight=float(weight),family=group))
        if len(chosen)==6: break
    return chosen


def blend_learned(frame,predictions,weight):
    pct=predictions.groupby(frame.trade_date).rank(pct=True).fillna(.5)
    blended=(1-weight)*frame.rank_score+weight*pct
    return blended.where(pd.to_datetime(frame.trade_date).dt.year.ge(2021),frame.rank_score)


class EarlyExitOverlay(BroadExitRules):
    """Isolate early-exit information while retaining the existing day20 clock."""
    def should_exit(self,ts_code,trade_date,position,bar):
        reason=super().should_exit(ts_code,trade_date,position,bar)
        if reason is not None: return reason
        state=self.states[ts_code]
        if int(bar['ordinal'])-state.first_ordinal+1>=20: return 'max_holding'
        return None


def run_followup(parent=OUTPUT):
    output=parent/'rank-followup';output.mkdir(parents=True,exist_ok=True)
    panel=pd.read_parquet(parent/'candidate_panel.parquet')
    predictions=pd.read_parquet(parent/'learned_scores.parquet')
    choices=discovery_shortlist(pd.read_csv(parent/'ranking_screen.csv'))
    trials=[dict(id='single_'+c['id'].replace(':','_'),**{k:v for k,v in c.items() if k!='id'},source='single') for c in choices]
    trials += [dict(id=f'{name}_blend{int(w*100)}',source=name,weight=w) for name in ('wf_ridge_win','wf_ridge_return') for w in (.25,.5,.75)]
    trials += [dict(id=f'overlay_{trigger}_{gate}',source='exit_overlay',trigger=trigger,profit_gate=.05 if gate=='profit' else 0.)
               for trigger in ('upper_shadow','climax','fractal','macd_div','rsi_div','distribution') for gate in ('any','profit')]
    _write_json(output/'registry.json',dict(trials=trials,selection='2016-2020 only',choices=choices))
    spec,bars,ranked,_,strong,actions,benchmark,calendar,metadata=_prepare(QuantSettings.from_env())
    ranked=ranked.loc[ranked.entry_hit].reset_index(drop=True)
    bars,_,_=prepare_broad(QuantSettings.from_env(),bars,ranked,calendar,metadata)
    costs=CostModel.load_defaults();engine=BacktestEngine(bars,1e6,costs,valuation_field='close',corporate_actions=actions)
    rows=[];yearly=[]
    for trial in trials:
        print('[D32 followup] '+trial['id'],flush=True)
        if trial['source']=='exit_overlay': top=ranked
        else:
            scores=(rank_scores(panel,trial['feature'],trial['direction'],trial['weight']) if trial['source']=='single'
                    else blend_learned(panel,predictions[trial['source']],trial['weight']))
            aligned=ranked[['ts_code','trade_date']].merge(panel[['ts_code','trade_date']].assign(score=scores),on=['ts_code','trade_date'],validate='one_to_one')
            if aligned.score.isna().any(): raise ValueError('missing aligned score')
            top=select_top3(ranked,aligned.score)
        frame=top.loc[top.entry_hit,['ts_code','trade_date','entry_hit','rank_score']].rename(columns={'entry_hit':HIT_COLUMN,'rank_score':SCORE_COLUMN})
        states={}
        rules=(EarlyExitOverlay(states,trial) if trial['source']=='exit_overlay' else _StrategyOneExitRules(spec,frame,bars,params=FIXED_EXIT_PARAMS))
        raw=_SignalExecutor(spec,frame,rules,costs)
        provider=RecentCohortPositionCap(RegimePositionCap(raw,strong),rule='any_loss')
        if trial['source']=='exit_overlay':
            provider=ConfirmAddExecutor(provider,states=states,raw=raw,strong_dates=strong,variant='none',split=False,lot_size=costs.lot_size)
        _reset_order_counter(); result=engine.run(provider)
        trades=add_signal_dates(closed_episode_rows(result.fills,result.corporate_actions),result.orders,result.fills)
        metrics=dict(candidate_id=trial['id'],**event_metrics(trades,signal_count=len(frame),buy_event_count=sum(f.side==OrderSide.BUY for f in result.fills)))
        metrics.update(compute_metrics(result.equity_curve,result.fills,decisions=result.decisions,benchmark=benchmark,corporate_actions=result.corporate_actions))
        for name,(a,b) in SEGMENTS.items():metrics.update({name+'_'+k:v for k,v in portfolio_segment_metrics(result.equity_curve,a,b).items()})
        metrics['open_positions']=sum(p.total_shares>0 for p in result.final_portfolio.positions.values())
        folder=output/trial['id'];folder.mkdir(exist_ok=True)
        pd.DataFrame(trades).to_csv(folder/'trades.csv',index=False);result.equity_curve.to_csv(folder/'equity.csv',index=False)
        pd.DataFrame([asdict(f) for f in result.fills]).to_csv(folder/'fills.csv',index=False)
        pd.DataFrame([asdict(o) for o in result.orders]).to_csv(folder/'orders.csv',index=False)
        _write_json(folder/'metrics.json',metrics)
        order_dates={o.order_id:o.signal_date for o in result.orders}
        audit=dict(next_open=all(f.trade_date>order_dates[original_order_id(f.order_id)] for f in result.fills),
                   min_cash=float(result.equity_curve.cash.min()),buy_lots=all(f.quantity%100==0 for f in result.fills if f.side==OrderSide.BUY))
        _write_json(folder/'audit.json',audit)
        if not audit['next_open'] or not audit['buy_lots'] or audit['min_cash']<-.01:raise ValueError('followup audit failed')
        rows.append(metrics);yearly.extend(yearly_event_rows(trial['id'],trades))
        pd.DataFrame(rows).to_csv(output/'comparison.csv',index=False);pd.DataFrame(yearly).to_csv(output/'yearly.csv',index=False)
        print(f"CAGR={metrics['annualized_return']:.4f} DD={metrics['max_drawdown']:.4f} win={metrics['event_win_rate']:.4f}",flush=True)
    metadata.update(status='complete',trial_count=len(trials),costs=costs.to_dict(),
        code_sha256=_sha256(Path(__file__)),audit_code_sha256=_sha256(Path(__file__).with_name('broad_audit.py')),inputs={name:_sha256(parent/name) for name in ('candidate_panel.parquet','learned_scores.parquet','ranking_screen.csv')},
        output_hashes={str(p.relative_to(output)):_sha256(p) for p in output.rglob('*') if p.is_file() and p.name!='manifest.json'})
    _write_json(output/'manifest.json',metadata)
    return dict(status='complete',trials=len(trials))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--parent',type=Path,default=OUTPUT)
    args=parser.parse_args()
    print(run_followup(args.parent))
