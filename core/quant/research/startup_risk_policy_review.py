"""Independent D44 cash/share ledger, causal features and saved-policy audit."""
from dataclasses import replace
from pathlib import Path
import json
import hashlib
import numpy as np
import pandas as pd
from core.quant.contracts import OrderSide,Fill
from core.quant.engine.costs import CostModel
from core.quant.engine.corporate_actions import CorporateActionBook,CorporateActionEvent
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.startup_attribution import JOINT,training_rows
from core.quant.research.startup_policy_labels import build_labels,annual_models
from core.quant.research.conditional_continuation import predict_pair
from core.quant.research.startup_risk_policy import RiskPolicyEngine
from core.quant.research.strategy_one_d44 import OUTPUT,D42,D43,verify_completed
from core.quant.research.strategy_one_d44 import PERIODS,path_risk_intervals
from core.quant.research.executable_exit_paths import FixedEntryPath
from core.quant.research.expanded_exit_paths import _label


def grouped(frame,column):
    return {str(day):part.to_dict('records') for day,part in frame.assign(**{column:frame[column].map(str)}).groupby(column)}


def volatility_reference(frame):
    frame=frame.copy()
    target=frame.portfolio_return.rolling(60,min_periods=60).std().shift(1)
    market=frame.market_return.rolling(60,min_periods=60).std().shift(1)
    ratio=target/market.where(market.gt(0))
    frame['lag_target_volatility']=target
    frame['lag_market_volatility']=market
    frame['reference_capped']=ratio.gt(1)
    frame['reference_available']=ratio.notna()&np.isfinite(ratio)
    frame['reference_weight']=ratio.clip(0,1).where(frame.reference_available,0.)
    frame['reference_return']=frame.market_return.fillna(0.)*frame.reference_weight
    frame['reference_equity']=(1+frame.reference_return).cumprod()
    return frame


def benchmark_diagnostics():
    rows=[]
    for scope in ['d23','top3']:
        frame=pd.read_csv(OUTPUT/(scope+'_market_reference.csv'))
        frame=frame.loc[pd.to_datetime(frame.trade_date).ge(pd.Timestamp('2016-01-04'))].copy()
        reference=volatility_reference(frame)
        reference.to_csv(OUTPUT/(scope+'_volatility_reference.csv'),index=False)
        curve=np.r_[1.,reference.reference_equity.to_numpy(float)]
        dd=float((1-curve/np.maximum.accumulate(curve)).max())
        rows.append(dict(scope=scope,method='prior60d_vol_ratio_capped1_no_leverage',
            available_dates=int(reference.reference_available.sum()),capped_dates=int(reference.reference_capped.sum()),
            mean_reference_weight=reference.reference_weight.mean(),total_return=curve[-1]-1,
            annualized_return=curve[-1]**(252/len(reference))-1,max_drawdown=dd,
            annualized_volatility=reference.reference_return.std()*np.sqrt(252)))
    pd.DataFrame(rows).to_csv(OUTPUT/'volatility_diagnostics.csv',index=False)
    return rows


def validate_ledger(fills,actions,samples,curve,quotes,costs,models):
    """Rebuild total economic cash (including receivables) and share-cost state."""
    fills=fills.copy();fills['trade_date']=fills.trade_date.map(str)
    curve=curve.copy();curve['trade_date']=curve.trade_date.map(str)
    quotes=quotes.copy();quotes['trade_date']=quotes.trade_date.map(str)
    quote=quotes.set_index(['ts_code','trade_date'])
    if quote.index.has_duplicates:raise ValueError('duplicate independent quotes')
    by_fill=grouped(fills,'trade_date')
    by_action=grouped(actions,'effective_date') if len(actions) else {}
    by_sample=grouped(samples,'trade_date') if len(samples) else {}
    cash=1e6;positions={};last={};checked=0
    for day,equity in zip(curve.trade_date,curve.equity):
        for event in by_action.get(day,[]):
            cash+=event['cash_amount']
            p=positions.setdefault(event['ts_code'],dict(shares=0,cost=0.,entry_date=None))
            p['shares']+=event['stock_shares']
        for fill in by_fill.get(day,[]):
            p=positions.setdefault(fill['ts_code'],dict(shares=0,cost=0.,entry_date=None))
            side=OrderSide(fill['side']);q=int(fill['quantity']);price=float(fill['price'])
            bar=quote.loc[(fill['ts_code'],day)]
            if abs(price-costs.fill_price(side,float(bar.open)))>1e-7:raise ValueError('raw next-open price mismatch')
            fees=costs.costs(side,price,q)
            for name in ['commission','stamp_duty','transfer_fee']:
                if abs(fill[name]-getattr(fees,name))>1e-7:raise ValueError('fee mismatch')
            debit=price*q+fees.total
            if side==OrderSide.BUY:
                if q%100 or p['shares']!=0:raise ValueError('buy lot / repeated entry')
                cash-=debit;p['cost']+=debit;p['shares']+=q;p['entry_date']=day
            else:
                if q>p['shares'] or day<=p['entry_date']:raise ValueError('sell shares / T+1')
                p['cost']*=1-q/p['shares'];p['shares']-=q;cash+=price*q-fees.total
        value=cash
        for code,p in positions.items():
            if p['shares']<=0:continue
            if (code,day) in quote.index:
                price=float(quote.loc[(code,day),'close'])
                if np.isfinite(price) and price>0:last[code]=price
            value+=p['shares']*last.get(code,0.)
        if abs(value-float(equity))>1e-5:raise ValueError(f'equity cash/share reconstruction: {day} {value} != {equity}')
        for sample in by_sample.get(day,[]):
            p=positions[sample['ts_code']];bar=quote.loc[(sample['ts_code'],day)]
            entry=quote.loc[(sample['ts_code'],p['entry_date'])]
            age=int(bar.ordinal)-int(entry.ordinal)+1
            average=p['cost']/p['shares']
            expected=dict(age=age,market_breadth60=bar.market_breadth60,market_change5=bar.market_change5,
                stop_distance=float(bar.close)/(average*.93)-1,volatility=-float(bar.low_volatility))
            if sample['total_shares']!=p['shares'] or abs(sample['average_cost']-average)>1e-8:
                raise ValueError('causal share/cost mismatch')
            if p['entry_date']!=str(sample['entry_date']):raise ValueError('actual entry alignment')
            if not np.allclose([sample[c] for c in JOINT],[expected[c] for c in JOINT],equal_nan=True,rtol=0,atol=1e-9):
                raise ValueError('causal feature mismatch')
            vector=np.array([[expected[c] for c in JOINT]],float)
            if np.isfinite(vector).all():
                fit=models[pd.Timestamp(day).year]
                prob=float(predict_pair(fit['model'],vector)[1][0])
                if abs(sample['risk_prediction']-prob)>1e-9 or sample['threshold']!=fit['threshold']:
                    raise ValueError('live annual prediction mismatch')
            checked+=1
    return dict(fills=len(fills),equity_dates=len(curve),states=checked,closing_equity=value)


def validate_selection(samples,requests,mode):
    if len(samples)==0:
        if len(requests):raise ValueError('requests without samples')
        return 0
    work=samples.loc[~samples.already_handled.astype(bool)&np.isfinite(samples.risk_prediction)].copy()
    expected=set()
    for (day,age),part in work.groupby(['trade_date','age']):
        threshold=part.threshold.iloc[0]
        high=part.loc[part.risk_prediction.gt(threshold)]
        if mode=='risk25':selected=high
        else:
            part=part.copy()
            part['hash']=part.apply(lambda x:hashlib.sha256(
                f'7|{day}|{int(age)}|{x.ts_code}|{x.entry_date}'.encode()).hexdigest(),axis=1)
            selected=part.sort_values(['hash','ts_code','entry_date']).head(len(high))
        expected.update((str(x.ts_code),str(x.entry_date),str(day)) for x in selected.itertuples())
    actual={(str(x.ts_code),str(x.entry_date),str(x.trade_date)) for x in requests.itertuples()}
    if actual!=expected:raise ValueError('selection / placebo count mismatch')
    if requests.duplicated(['ts_code','entry_date']).any():raise ValueError('repeated trim request')
    if not (requests.quantity.eq((requests.shares*.25).astype(int)//100*100)).all():raise ValueError('trim lot fraction')
    return len(actual)


def pending_label_check():
    """Both source paths with sale before stock listing: repair must not change labels."""
    from core.quant.research.strategy_one_d42 import prepare,episode_frames
    entries,buys,originals,_,histories,calendar,action_map,costs,_,_=prepare()
    ids={'ord-00001731','ord-00001840'}
    source=pd.read_parquet(D42/'paths.parquet');source=source.loc[source.scenario.eq('risk7_h20')].set_index('episode_id')
    rows=[]
    for entry in entries:
        if entry.episode_id not in ids:continue
        expected=source.loc[entry.episode_id]
        end=(pd.Timestamp(expected.maturity_date)+pd.Timedelta(days=14)).date()
        bars=histories[entry.ts_code];bars=bars.loc[bars.trade_date.between(entry.signal_date,end)]
        days=[d for d in calendar if entry.signal_date<=d<=end]
        provider=FixedEntryPath(entry,bars,20,True)
        engine=RiskPolicyEngine(bars,1e9,costs,corporate_actions=CorporateActionBook(action_map[entry.ts_code]),cancelled=set())
        engine.market.dates=days;result=engine.run(provider)
        label=_label(entry,provider,engine,result,20,True,days[-1])
        for name in ['economic_net_pnl','economic_return_pct','quantity_sold']:
            if abs(label[name]-expected[name])>1e-7:raise ValueError('pending-share source label changes')
        if label['exit_date']!=expected.exit_date or label['maturity_date']!=expected.maturity_date:
            raise ValueError('pending-share source maturity changes')
        rows.append(dict(episode_id=entry.episode_id,repairs=len(engine.cost_repairs),economic_label_unchanged=True))
    if len(rows)!=2:raise ValueError('pending source coverage')
    return rows


def review():
    registry=json.loads((OUTPUT/'trial_registry.json').read_text(encoding='utf-8'));identity=registry['identity']
    if r._sha256(OUTPUT/'SPEC.md')!=registry['spec']:raise ValueError('spec drift')
    for name,digest in registry['code'].items():
        if r._sha256(Path(__file__).with_name(name))!=digest:raise ValueError('execution code drift: '+name)
    for name,digest in registry['source_hashes'].items():
        if r._sha256(Path(name))!=digest:raise ValueError('source drift: '+name)
    panel=pd.read_parquet(OUTPUT/'panel.parquet')
    rebuilt=build_labels(pd.read_parquet(D43/'panel.parquet'),pd.read_parquet(D42/'paths.parquet'))
    pd.testing.assert_frame_equal(panel,rebuilt,check_dtype=False,check_exact=True)
    models,learning,predictions,quality=annual_models(panel)
    if json.dumps(learning,sort_keys=True)!=json.dumps(json.loads((OUTPUT/'learning_audit.json').read_text(encoding='utf-8')),sort_keys=True):
        raise ValueError('refit annual model drift')
    pd.testing.assert_frame_equal(predictions,pd.read_parquet(OUTPUT/'predictions.parquet'),check_dtype=False,check_exact=True)
    pd.testing.assert_frame_equal(quality,pd.read_csv(OUTPUT/'model_quality.csv'),check_dtype=False,rtol=1e-12,atol=1e-12)
    for year in models:
        train=training_rows(panel,f'{year}-01-01',JOINT)
        if pd.to_datetime(train.maturity_date).max()>=pd.Timestamp(f'{year}-01-01'):raise ValueError('future label')
    cache=json.loads((D42/'feature_cache.json').read_text(encoding='utf-8'))
    if r._sha256(Path(cache['path']))!=cache['sha256']:raise ValueError('quote cache drift')
    quotes=pd.read_parquet(cache['path'],columns=['ts_code','trade_date','open','close','ordinal',
        'low_volatility','market_breadth60','market_change5'])
    summary=pd.read_csv(OUTPUT/'comparison.csv');checks={}
    for row in summary.itertuples():
        folder=OUTPUT/row.candidate_id
        if not verify_completed(folder,identity):raise ValueError('incomplete account')
        fills=pd.read_csv(folder/'fills.csv');actions=pd.read_csv(folder/'corporate_actions.csv')
        samples=pd.read_parquet(folder/'samples.parquet');requests=pd.read_csv(folder/'requests.csv')
        curve=pd.read_csv(folder/'equity.csv');costs=CostModel.load_defaults()
        if row.stress:costs=replace(costs,slippage_rate=.002)
        part=quotes.loc[quotes.ts_code.isin(fills.ts_code.unique())]
        check=validate_ledger(fills,actions,samples,curve,part,costs,models)
        check['selection_requests']=validate_selection(samples,requests,row.policy)
        typed=[]
        for item in fills.to_dict('records'):
            item['side']=OrderSide(item['side']);item['trade_date']=pd.Timestamp(item['trade_date']).date();typed.append(Fill(**item))
        events=[CorporateActionEvent(ts_code=x.ts_code,effective_date=pd.Timestamp(x.effective_date).date(),
            cash_amount=x.cash_amount,stock_shares=x.stock_shares) for x in actions.itertuples()]
        trades=pd.DataFrame(r.closed_episode_rows(typed,events));saved=pd.read_csv(folder/'trades.csv')
        joined=trades.merge(saved,on=['ts_code','entry_date','exit_date'],validate='one_to_one',suffixes=('_r','_s'))
        if len(joined)!=len(saved):raise ValueError('closed trade linkage')
        for name in ['net_pnl','return_pct','quantity_bought','quantity_sold']:
            if not np.allclose(joined[name+'_r'],joined[name+'_s'],rtol=0,atol=1e-7):raise ValueError('closed cashflow drift')
        metrics=r.compute_metrics(curve,typed,corporate_actions=events)
        for name in ['annualized_return','max_drawdown','sharpe','calmar','win_rate','profit_factor','capital_utilization']:
            if abs(metrics[name]-getattr(row,name))>1e-10:raise ValueError('account metric mismatch: '+name)
        check['closed_trades']=len(saved);checks[row.candidate_id]=check
    intervals=[];risk_rows=[]
    cal=pd.DatetimeIndex(pd.read_csv(OUTPUT/'d23_baseline/equity.csv').trade_date.iloc[1:])
    for scope in ['d23','top3']:
        baseline=pd.read_csv(OUTPUT/(scope+'_baseline')/'equity.csv')
        for mode in ['risk25','placebo25']:
            name=scope+'_'+mode;curve=pd.read_csv(OUTPUT/name/'equity.csv')
            delta=r.paired_log_returns(curve,baseline)
            for period,lo,hi in PERIODS:
                dates=cal[(cal.year>=lo)&(cal.year<=hi)]
                part=delta.loc[(delta.index.year>=lo)&(delta.index.year<=hi)]
                intervals.append(dict(candidate_id=name,period=period,**r.calendar_bootstrap(part,dates,block_length=60,samples=1000,seed=7)))
                risk_rows.append(dict(candidate_id=name,period=period,**path_risk_intervals(curve,baseline,dates)))
    for item,p in zip(intervals,r.holm_adjust([x['p_centered'] for x in intervals])):item['holm_p']=p
    for filename,expected in [('intervals.csv',intervals),('risk_intervals.csv',risk_rows)]:
        pd.testing.assert_frame_equal(pd.DataFrame(expected),pd.read_csv(OUTPUT/filename),check_dtype=False,rtol=1e-10,atol=1e-12)
    pending=pending_label_check();references=benchmark_diagnostics()
    result=dict(status='passed',label_states=len(panel),models=len(learning),predictions=len(predictions),
        account_checks=checks,pending_source_labels=pending,volatility_references=references,
        paired_tests_checked=len(intervals),risk_intervals_checked=len(risk_rows),formal_strategy='unchanged D23',
        review_code_sha256=r._sha256(Path(__file__)))
    r._write_json(OUTPUT/'independent_review.json',result)
    return result


if __name__=='__main__':print(review())
