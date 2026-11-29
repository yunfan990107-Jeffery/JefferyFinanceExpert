"""Six preregistered staged-exit portfolios with independently extended labels."""
from dataclasses import asdict
from pathlib import Path
import json
import duckdb
import numpy as np
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.holding_state_exit import FEATURES
from core.quant.research.staged_exit import annual_trees,StagedExitRules

OUTPUT=Path('research/backtests/2026-10-10-d36-staged-exit')
D35=Path('research/backtests/2026-10-10-d35-holding-state')
MODES=['top3_baseline','early5','early8','extend','extend_trend','combined']


def build_forward_panel(bars,trades,costs):
    work=bars.sort_values(['ts_code','trade_date']).copy()
    work['trade_date']=pd.to_datetime(work.trade_date)
    work['adj_open']=work.open*work.continuous_close/work.close
    fields=['open','high','low','close','up_limit','down_limit','volume_shares','adj_open']
    quality=np.isfinite(work[fields].to_numpy(float)).all(axis=1)
    work['can_sell']=quality & ~work.is_suspended.fillna(True) & work.open.gt(work.down_limit*(1+1e-9))
    work['capacity']=(work.volume_shares*costs.max_volume_participation//costs.lot_size)*costs.lot_size
    grouped=work.groupby('ts_code',sort=False)
    for horizon in (1,6):
        for c in ['adj_open','can_sell','capacity','trade_date']:
            work[f'future{horizon}_{c}']=grouped[c].shift(-horizon)
    episodes=trades.copy();episodes['episode_id']=episodes.entry_order_id
    for c in ['entry_date','exit_date']:episodes[c]=pd.to_datetime(episodes[c])
    if episodes.episode_id.duplicated().any():raise ValueError('duplicate episode')
    con=duckdb.connect()
    try:
        con.register('bars',work);con.register('episodes',episodes)
        panel=con.execute('''SELECT b.*,e.episode_id,e.exit_date AS original_exit,e.quantity_bought,
            initial.adj_open AS anchor,initial.ordinal AS first_ordinal
            FROM episodes e JOIN bars initial ON e.ts_code=initial.ts_code AND e.entry_date=initial.trade_date
            JOIN bars b ON e.ts_code=b.ts_code AND b.ordinal>=initial.ordinal AND b.ordinal<initial.ordinal+40
            AND (b.trade_date<e.exit_date OR e.exit_reason='max_holding')
            ORDER BY e.episode_id,b.trade_date''').df()
    finally:con.close()
    if panel.duplicated(['episode_id','trade_date']).any():raise ValueError('duplicate holding state')
    peak=panel.groupby('episode_id').continuous_close.cummax()
    panel['age']=panel.ordinal-panel.first_ordinal+1
    panel['current_return']=panel.continuous_close/panel.anchor-1
    panel['peak_return']=peak/panel.anchor-1
    panel['drawdown']=panel.continuous_close/peak-1
    panel['distance5']=panel.continuous_close/panel.ma5-1
    panel['distance20']=panel.continuous_close/panel.ma20-1
    panel['volatility']=-panel.low_volatility;panel['momentum']=panel.momentum_change
    available=pd.Series(True,index=panel.index)
    for horizon in (1,6):
        available &= panel[f'future{horizon}_can_sell'].eq(True)&panel[f'future{horizon}_capacity'].ge(panel.quantity_bought)
    panel['target']=(panel.future6_adj_open/panel.future1_adj_open-1).where(available)
    panel['label_date']=panel.future6_trade_date
    return panel[['episode_id','ts_code','trade_date','original_exit','label_date',*FEATURES,'target']]


def run():
    OUTPUT.mkdir(parents=True,exist_ok=True)
    parent=r.OUTPUT
    for source in [D35,parent]:
        manifest=json.loads((source/'manifest.json').read_text(encoding='utf-8'))
        for name,digest in manifest['output_hashes'].items():
            if r._sha256(source/name)!=digest:raise ValueError('frozen artifact drift: '+name)
    r._write_json(OUTPUT/'registry.json',dict(trials=MODES,max_holding=40,early_threshold=-.01,extension_threshold=.005,
        learning='annual, fully matured episodes, depth3 weighted tree',formal_strategy='unchanged D23'))
    print('[D36] fitting nonlinear remaining-value models',flush=True)
    remaining,remaining_audit=annual_trees(pd.read_parquet(D35/'holding_panel.parquet'))
    spec,bars,ranked,_,strong,actions,benchmark,calendar,metadata=r._prepare(r.QuantSettings.from_env())
    costs=r.CostModel.load_defaults()
    print('[D36] building independent forward-five-day states',flush=True)
    panel=build_forward_panel(bars,pd.read_csv(parent/'trades.csv'),costs)
    panel.to_parquet(OUTPUT/'forward_panel.parquet',index=False)
    future,future_audit=annual_trees(panel,forward=True)
    r._write_json(OUTPUT/'learning_audit.json',dict(remaining=remaining_audit,forward=future_audit))
    r._write_json(OUTPUT/'panel_audit.json',dict(rows=len(panel),episodes=panel.episode_id.nunique(),
        available_targets=int(panel.target.notna().sum()),beyond20_rows=int(panel.age.gt(20).sum()),
        future_after_decision=bool(panel.loc[panel.target.notna()].label_date.gt(panel.loc[panel.target.notna()].trade_date).all()),
        independent_horizon=5,price_proxy_not_account_pnl=True))
    top=r.select_top3(ranked,ranked.rank_score.to_numpy())
    frame=top.loc[top.entry_hit,['ts_code','trade_date','entry_hit','rank_score']].rename(columns={'entry_hit':r.HIT_COLUMN,'rank_score':r.SCORE_COLUMN})
    engine=r.BacktestEngine(bars,1e6,costs,valuation_field='close',corporate_actions=actions)
    rows=[];curves={};intervals=[]
    for mode in MODES:
        print('[D36] '+mode,flush=True)
        rules=(r._StrategyOneExitRules(spec,frame,bars,params=r.FIXED_EXIT_PARAMS) if mode=='top3_baseline' else
            StagedExitRules(spec,frame,bars,params=r.FIXED_EXIT_PARAMS,models=dict(remaining=remaining,forward=future),mode=mode))
        raw=r._SignalExecutor(spec,frame,rules,costs)
        provider=r.RecentCohortPositionCap(r.RegimePositionCap(raw,strong),rule='any_loss')
        r._reset_order_counter();result=engine.run(provider)
        trades=r.add_signal_dates(r.closed_episode_rows(result.fills,result.corporate_actions),result.orders,result.fills)
        metrics=dict(candidate_id=mode,**r.event_metrics(trades,signal_count=len(frame),buy_event_count=sum(f.side==r.OrderSide.BUY for f in result.fills)))
        metrics.update(r.compute_metrics(result.equity_curve,result.fills,decisions=result.decisions,benchmark=benchmark,corporate_actions=result.corporate_actions))
        metrics['early_count']=sum(t.get('exit_reason')=='nonlinear_early' for t in trades)
        metrics['extension_exit_count']=sum(t.get('exit_reason')=='extension_rejected' for t in trades)
        for name,(a,b) in r.SEGMENTS.items():metrics.update({name+'_'+k:v for k,v in r.portfolio_segment_metrics(result.equity_curve,a,b).items()})
        folder=OUTPUT/mode;folder.mkdir(exist_ok=True)
        for filename,items in [('fills',result.fills),('orders',result.orders)]:
            pd.DataFrame([asdict(item) for item in items]).to_csv(folder/(filename+'.csv'),index=False)
        pd.DataFrame(trades).to_csv(folder/'trades.csv',index=False);result.equity_curve.to_csv(folder/'equity.csv',index=False)
        dates={o.order_id:o.signal_date for o in result.orders}
        r._write_json(folder/'audit.json',dict(next_open=all(f.trade_date>dates[r.original_order_id(f.order_id)] for f in result.fills),
            buy_lots=all(f.quantity%100==0 for f in result.fills if f.side==r.OrderSide.BUY),min_cash=float(result.equity_curve.cash.min())))
        if not r.execution_check(folder,metrics['closed_event_count']):raise ValueError('execution audit failed')
        r._write_json(folder/'metrics.json',metrics);curves[mode]=result.equity_curve
        if mode=='top3_baseline':
            expected=pd.read_csv(parent/'rank/comparison.csv').set_index('candidate_id').loc[mode]
            fields=['annualized_return','max_drawdown','sharpe','closed_event_count','event_win_rate','average_event_return']
            parity={k:abs(metrics[k]-expected[k])<1e-8 for k in fields}
            if not all(parity.values()):raise ValueError('baseline mismatch')
            r._write_json(OUTPUT/'baseline_parity.json',parity)
        else:
            delta=r.paired_log_returns(curves[mode],curves['top3_baseline'])
            for period,lo,hi in [('full',2016,2026),('2021-2024',2021,2024),('2025-2026',2025,2026)]:
                part=delta.loc[(delta.index.year>=lo)&(delta.index.year<=hi)]
                intervals.append(dict(candidate_id=mode,period=period,**r.calendar_bootstrap(part,part.index)))
        rows.append(metrics);pd.DataFrame(rows).to_csv(OUTPUT/'comparison.csv',index=False)
        print(f"CAGR={metrics['annualized_return']:.4f} DD={metrics['max_drawdown']:.4f} early={metrics['early_count']}",flush=True)
    for item,p in zip(intervals,r.holm_adjust([i['p_centered'] for i in intervals])):item['holm_p']=p
    pd.DataFrame(intervals).to_csv(OUTPUT/'intervals.csv',index=False)
    metadata.update(status='complete',trials=len(rows),formal_strategy='unchanged D23',costs=costs.to_dict(),
        input_hashes=dict(d35_panel=r._sha256(D35/'holding_panel.parquet'),d33_trades=r._sha256(parent/'trades.csv')),
        code_hashes={p.name:r._sha256(p) for p in [Path(__file__),Path(__file__).with_name('staged_exit.py')]},
        output_hashes={str(p.relative_to(OUTPUT)):r._sha256(p) for p in OUTPUT.rglob('*') if p.is_file() and p.name!='manifest.json'})
    r._write_json(OUTPUT/'manifest.json',metadata)

if __name__=='__main__':run()
