"""Full-account industry-ranking replay; formal strategy remains frozen."""
from dataclasses import asdict
from pathlib import Path
import json
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.industry_episode_rank import FACTORS,fixed_scores,learned_scores
from core.quant.data.repository import QuantRepository

OUTPUT=Path('research/backtests/2026-10-10-d34-industry-screen/replay')


def load_context(labels,settings):
    repo=QuantRepository(settings.db_path,read_only=True)
    keys=labels[['ts_code','trade_date']].copy()
    keys['trade_date']=pd.to_datetime(keys.trade_date).dt.date
    try:
        repo.connection.register('d34_keys',keys)
        fields=', '.join(f"TRY_CAST(json_extract_string(s.payload_json,'$.{c}') AS DOUBLE) AS {c}" for c in FACTORS)
        context=repo.connection.execute(f'''SELECT k.ts_code,k.trade_date,{fields}
            FROM d34_keys k LEFT JOIN raw_industry_member i
            ON k.ts_code=i.ts_code AND k.trade_date>=i.in_date
            AND (i.out_date IS NULL OR k.trade_date<i.out_date)
            LEFT JOIN industry_state_daily s ON k.trade_date=s.trade_date AND i.index_code=s.index_code
            AND s.feature_version='industry.sw_l1.v1' ''').df()
    finally: repo.close()
    context['trade_date']=pd.to_datetime(context.trade_date)
    result=labels.merge(context,on=['ts_code','trade_date'],validate='one_to_one',sort=False)
    if len(result)!=len(labels):raise ValueError('missing industry key')
    return result


def run():
    parent=r.OUTPUT
    frozen=json.loads((parent/'manifest.json').read_text(encoding='utf-8'))
    for name,digest in frozen['output_hashes'].items():
        if r._sha256(parent/name)!=digest:raise ValueError('D33 input drift: '+name)
    settings=r.QuantSettings.from_env()
    labels=load_context(pd.read_parquet(parent/'labels.parquet'),settings)
    scores=fixed_scores(labels)
    scores['annual_industry'],learning=learned_scores(labels)
    scores.insert(0,'top3_baseline',labels.rank_score)
    OUTPUT.mkdir(parents=True,exist_ok=True)
    r._write_json(OUTPUT/'registry.json',dict(trials=list(scores),weight=.25,source_sha256=r._sha256(parent/'labels.parquet')))
    r._write_json(OUTPUT/'learning_audit.json',learning)
    scores.to_parquet(OUTPUT/'scores.parquet',index=False)
    spec,bars,ranked,_,strong,actions,benchmark,calendar,metadata=r._prepare(settings)
    ranked=ranked.loc[ranked.entry_hit].copy()
    costs=r.CostModel.load_defaults()
    engine=r.BacktestEngine(bars,1e6,costs,valuation_field='close',corporate_actions=actions)
    rows=[];curves={};intervals=[]
    for cid in scores:
        print('[D34] '+cid,flush=True)
        top=r.select_top3(ranked,r.align_scores(ranked,labels,scores[cid]))
        frame=top.loc[top.entry_hit,['ts_code','trade_date','entry_hit','rank_score']].rename(columns={'entry_hit':r.HIT_COLUMN,'rank_score':r.SCORE_COLUMN})
        raw=r._SignalExecutor(spec,frame,r._StrategyOneExitRules(spec,frame,bars,params=r.FIXED_EXIT_PARAMS),costs)
        provider=r.RecentCohortPositionCap(r.RegimePositionCap(raw,strong),rule='any_loss')
        r._reset_order_counter();result=engine.run(provider)
        trades=r.add_signal_dates(r.closed_episode_rows(result.fills,result.corporate_actions),result.orders,result.fills)
        metrics=dict(candidate_id=cid,**r.event_metrics(trades,signal_count=len(frame),buy_event_count=sum(f.side==r.OrderSide.BUY for f in result.fills)))
        metrics.update(r.compute_metrics(result.equity_curve,result.fills,decisions=result.decisions,benchmark=benchmark,corporate_actions=result.corporate_actions))
        for name,(a,b) in r.SEGMENTS.items():metrics.update({name+'_'+k:v for k,v in r.portfolio_segment_metrics(result.equity_curve,a,b).items()})
        folder=OUTPUT/cid;folder.mkdir(exist_ok=True)
        for filename,items in [('fills',result.fills),('orders',result.orders)]:
            pd.DataFrame([asdict(item) for item in items]).to_csv(folder/(filename+'.csv'),index=False)
        pd.DataFrame(trades).to_csv(folder/'trades.csv',index=False)
        result.equity_curve.to_csv(folder/'equity.csv',index=False)
        r._write_json(folder/'metrics.json',metrics)
        dates={o.order_id:o.signal_date for o in result.orders}
        r._write_json(folder/'audit.json',dict(
            next_open=all(f.trade_date>dates[r.original_order_id(f.order_id)] for f in result.fills),
            buy_lots=all(f.quantity%100==0 for f in result.fills if f.side==r.OrderSide.BUY),
            min_cash=float(result.equity_curve.cash.min())))
        if not r.execution_check(folder,metrics['closed_event_count']):raise ValueError('execution check failed')
        curves[cid]=result.equity_curve
        if cid=='top3_baseline':
            expected=pd.read_csv(parent/'rank/comparison.csv').set_index('candidate_id').loc[cid]
            fields=['annualized_return','max_drawdown','sharpe','closed_event_count','event_win_rate','average_event_return']
            parity={k:abs(metrics[k]-expected[k])<1e-8 for k in fields}
            if not all(parity.values()):raise ValueError('baseline mismatch')
            r._write_json(OUTPUT/'baseline_parity.json',parity)
        else:
            delta=r.paired_log_returns(curves[cid],curves['top3_baseline'])
            for period,lo,hi in [('full',2016,2026),('2021-2024',2021,2024),('2025-2026',2025,2026)]:
                part=delta.loc[delta.index.year.to_series(index=delta.index).between(lo,hi)]
                intervals.append(dict(candidate_id=cid,period=period,**r.calendar_bootstrap(part,part.index)))
        rows.append(metrics);pd.DataFrame(rows).to_csv(OUTPUT/'comparison.csv',index=False)
        print(f"CAGR={metrics['annualized_return']:.4f} DD={metrics['max_drawdown']:.4f} win={metrics['event_win_rate']:.4f}",flush=True)
    for item,p in zip(intervals,r.holm_adjust([i['p_centered'] for i in intervals])):item['holm_p']=p
    pd.DataFrame(intervals).to_csv(OUTPUT/'intervals.csv',index=False)
    metadata.update(status='complete',trials=len(rows),formal_strategy='unchanged D23',
        input_sha256=r._sha256(parent/'labels.parquet'),
        code_hashes={p.name:r._sha256(p) for p in [Path(__file__),Path(__file__).with_name('industry_episode_rank.py')]},
        output_hashes={str(p.relative_to(OUTPUT)):r._sha256(p) for p in OUTPUT.rglob('*') if p.is_file() and p.name!='manifest.json'})
    r._write_json(OUTPUT/'manifest.json',metadata)

if __name__=='__main__':run()
