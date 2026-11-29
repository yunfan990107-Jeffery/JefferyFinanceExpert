"""Build holding-day labels and replay three preregistered early exits."""
from dataclasses import asdict
from pathlib import Path
import json
import duckdb
import numpy as np
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.holding_state_exit import FEATURES,fit_models,HoldingStateExitRules

OUTPUT=Path('research/backtests/2026-10-10-d35-holding-state')


def build_panel(bars,trades,costs):
    work=bars.sort_values(['ts_code','trade_date']).copy()
    work['trade_date']=pd.to_datetime(work.trade_date)
    work['adj_open']=work.open*work.continuous_close/work.close
    required=['open','high','low','close','up_limit','down_limit','volume_shares','adj_open']
    quality=np.isfinite(work[required].to_numpy(float)).all(axis=1)
    work['can_sell']=quality & ~work.is_suspended.fillna(True) & work.open.gt(work.down_limit*(1+1e-9))
    work['capacity']=(work.volume_shares*costs.max_volume_participation//costs.lot_size)*costs.lot_size
    grouped=work.groupby('ts_code',sort=False)
    for column in ['adj_open','can_sell','capacity','trade_date']:
        work['next_'+column]=grouped[column].shift(-1)
    episodes=trades.copy()
    for column in ['entry_date','exit_date']:
        episodes[column]=pd.to_datetime(episodes[column])
    episodes['episode_id']=episodes.entry_order_id
    if episodes.episode_id.duplicated().any():raise ValueError('duplicate episode')
    con=duckdb.connect()
    try:
        con.register('bars',work);con.register('episodes',episodes)
        panel=con.execute('''SELECT b.*,e.episode_id,e.exit_date AS label_date,
            e.quantity_bought,initial.adj_open AS anchor,initial.ordinal AS first_ordinal,
            final.adj_open AS final_open FROM episodes e JOIN bars b
            ON e.ts_code=b.ts_code AND b.trade_date>=e.entry_date AND b.trade_date<e.exit_date
            JOIN bars initial ON e.ts_code=initial.ts_code AND e.entry_date=initial.trade_date
            JOIN bars final ON e.ts_code=final.ts_code AND e.exit_date=final.trade_date
            ORDER BY e.episode_id,b.trade_date''').df()
    finally:con.close()
    if panel.duplicated(['episode_id','trade_date']).any():raise ValueError('duplicate holding day')
    peak=panel.groupby('episode_id').continuous_close.cummax()
    panel['age']=panel.ordinal-panel.first_ordinal+1
    panel['current_return']=panel.continuous_close/panel.anchor-1
    panel['peak_return']=peak/panel.anchor-1
    panel['drawdown']=panel.continuous_close/peak-1
    panel['distance5']=panel.continuous_close/panel.ma5-1
    panel['distance20']=panel.continuous_close/panel.ma20-1
    panel['volatility']=-panel.low_volatility
    panel['momentum']=panel.momentum_change
    available=panel.next_can_sell.eq(True)&panel.next_capacity.ge(panel.quantity_bought)&panel.next_trade_date.le(panel.label_date)
    panel['target']=(panel.final_open/panel.next_adj_open-1).where(available)
    return panel[['episode_id','ts_code','trade_date','label_date',*FEATURES,'target']]


def run():
    OUTPUT.mkdir(parents=True,exist_ok=True)
    parent=r.OUTPUT
    frozen=json.loads((parent/'manifest.json').read_text(encoding='utf-8'))
    for name,digest in frozen['output_hashes'].items():
        if r._sha256(parent/name)!=digest:raise ValueError('D33 input drift')
    r._write_json(OUTPUT/'registry.json',dict(trials=['top3_baseline','remaining05','remaining10','remaining20'],
        thresholds=[-.005,-.01,-.02],target='adjusted open remaining-return proxy',formal_strategy='unchanged D23'))
    spec,bars,ranked,_,strong,actions,benchmark,calendar,metadata=r._prepare(r.QuantSettings.from_env())
    costs=r.CostModel.load_defaults()
    print('[D35] building holding-day training labels',flush=True)
    panel=build_panel(bars,pd.read_csv(parent/'trades.csv'),costs)
    panel.to_parquet(OUTPUT/'holding_panel.parquet',index=False)
    models,learning=fit_models(panel);r._write_json(OUTPUT/'learning_audit.json',learning)
    r._write_json(OUTPUT/'panel_audit.json',dict(rows=len(panel),episodes=panel.episode_id.nunique(),
        available_targets=int(panel.target.notna().sum()),
        strict_decision_before_exit=bool(panel.trade_date.lt(panel.label_date).all()),
        finite_features=int(np.isfinite(panel[FEATURES].to_numpy(float)).all(axis=1).sum())))
    top=r.select_top3(ranked,ranked.rank_score.to_numpy())
    frame=top.loc[top.entry_hit,['ts_code','trade_date','entry_hit','rank_score']].rename(columns={'entry_hit':r.HIT_COLUMN,'rank_score':r.SCORE_COLUMN})
    engine=r.BacktestEngine(bars,1e6,costs,valuation_field='close',corporate_actions=actions)
    rows=[];curves={};intervals=[]
    for cid,threshold in [('top3_baseline',None),('remaining05',-.005),('remaining10',-.01),('remaining20',-.02)]:
        print('[D35] '+cid,flush=True)
        rules=(r._StrategyOneExitRules(spec,frame,bars,params=r.FIXED_EXIT_PARAMS) if threshold is None else
               HoldingStateExitRules(spec,frame,bars,params=r.FIXED_EXIT_PARAMS,models=models,threshold=threshold))
        raw=r._SignalExecutor(spec,frame,rules,costs)
        provider=r.RecentCohortPositionCap(r.RegimePositionCap(raw,strong),rule='any_loss')
        r._reset_order_counter();result=engine.run(provider)
        trades=r.add_signal_dates(r.closed_episode_rows(result.fills,result.corporate_actions),result.orders,result.fills)
        metrics=dict(candidate_id=cid,**r.event_metrics(trades,signal_count=len(frame),buy_event_count=sum(f.side==r.OrderSide.BUY for f in result.fills)))
        metrics.update(r.compute_metrics(result.equity_curve,result.fills,decisions=result.decisions,benchmark=benchmark,corporate_actions=result.corporate_actions))
        metrics['model_exit_count']=sum(t.get('exit_reason')=='holding_state' for t in trades)
        for name,(a,b) in r.SEGMENTS.items():metrics.update({name+'_'+k:v for k,v in r.portfolio_segment_metrics(result.equity_curve,a,b).items()})
        folder=OUTPUT/cid;folder.mkdir(exist_ok=True)
        for filename,items in [('fills',result.fills),('orders',result.orders)]:
            pd.DataFrame([asdict(item) for item in items]).to_csv(folder/(filename+'.csv'),index=False)
        pd.DataFrame(trades).to_csv(folder/'trades.csv',index=False);result.equity_curve.to_csv(folder/'equity.csv',index=False)
        dates={o.order_id:o.signal_date for o in result.orders}
        r._write_json(folder/'audit.json',dict(next_open=all(f.trade_date>dates[r.original_order_id(f.order_id)] for f in result.fills),
            buy_lots=all(f.quantity%100==0 for f in result.fills if f.side==r.OrderSide.BUY),min_cash=float(result.equity_curve.cash.min())))
        if not r.execution_check(folder,metrics['closed_event_count']):raise ValueError('execution audit failed')
        r._write_json(folder/'metrics.json',metrics);curves[cid]=result.equity_curve
        if threshold is None:
            expected=pd.read_csv(parent/'rank/comparison.csv').set_index('candidate_id').loc[cid]
            fields=['annualized_return','max_drawdown','sharpe','closed_event_count','event_win_rate','average_event_return']
            parity={k:abs(metrics[k]-expected[k])<1e-8 for k in fields}
            if not all(parity.values()):raise ValueError('baseline mismatch')
            r._write_json(OUTPUT/'baseline_parity.json',parity)
        else:
            delta=r.paired_log_returns(curves[cid],curves['top3_baseline'])
            for period,lo,hi in [('full',2016,2026),('2021-2024',2021,2024),('2025-2026',2025,2026)]:
                part=delta.loc[(delta.index.year>=lo)&(delta.index.year<=hi)]
                intervals.append(dict(candidate_id=cid,period=period,**r.calendar_bootstrap(part,part.index)))
        rows.append(metrics);pd.DataFrame(rows).to_csv(OUTPUT/'comparison.csv',index=False)
        print(f"CAGR={metrics['annualized_return']:.4f} DD={metrics['max_drawdown']:.4f} exits={metrics['model_exit_count']}",flush=True)
    for item,p in zip(intervals,r.holm_adjust([i['p_centered'] for i in intervals])):item['holm_p']=p
    pd.DataFrame(intervals).to_csv(OUTPUT/'intervals.csv',index=False)
    metadata.update(status='complete',trials=len(rows),formal_strategy='unchanged D23',
        input_sha256=r._sha256(parent/'trades.csv'),
        code_hashes={p.name:r._sha256(p) for p in [Path(__file__),Path(__file__).with_name('holding_state_exit.py')]},
        output_hashes={str(p.relative_to(OUTPUT)):r._sha256(p) for p in OUTPUT.rglob('*') if p.is_file() and p.name!='manifest.json'})
    r._write_json(OUTPUT/'manifest.json',metadata)

if __name__=='__main__':run()
