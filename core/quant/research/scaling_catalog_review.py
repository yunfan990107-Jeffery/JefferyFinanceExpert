"""D50 independent cash-flow, shares, fee and first-entry-clock reconstruction."""
import numpy as np
import pandas as pd
from core.quant.contracts import OrderSide


def validate_ledger(fills,actions,samples,curve,quotes,costs,trades=None):
    frames=[]
    for frame in (fills,actions,samples,curve,quotes):
        frame=frame.copy()
        for key in ('trade_date','effective_date','entry_date'):
            if key in frame:
                frame[key]=frame[key].map(str)
        frames.append(frame)
    fills,actions,samples,curve,quotes=frames
    quote=quotes.set_index(['ts_code','trade_date'])
    if quote.index.has_duplicates:
        raise ValueError('duplicate quotes')
    def groups(frame,key):
        return {str(k):v.to_dict('records') for k,v in frame.groupby(key)} if len(frame) else {}
    fg,ag,sg=groups(fills,'trade_date'),groups(actions,'effective_date'),groups(samples,'trade_date')
    cash=1e6; positions={}; last={}; closed=[]; checked=0
    for day,nav in zip(curve.trade_date,curve.equity):
        for event in ag.get(day,[]):
            p=positions[event['ts_code']]
            cash+=event['cash_amount'];p['shares']+=event['stock_shares'];p['proceeds']+=event['cash_amount']
        for fill in fg.get(day,[]):
            code=fill['ts_code'];side=OrderSide(fill['side']);q=int(fill['quantity']);price=float(fill['price'])
            p=positions.setdefault(code,dict(shares=0,cost=0.,entry_date=None,last_buy=None,invested=0.))
            bar=quote.loc[(code,day)]
            if abs(price-costs.fill_price(side,float(bar.open)))>1e-7:
                raise ValueError('next-open price')
            fees=costs.costs(side,price,q)
            if any(abs(fill[k]-getattr(fees,k))>1e-7 for k in ('commission','stamp_duty','transfer_fee')):
                raise ValueError('fees')
            debit=q*price+fees.total
            if side==OrderSide.BUY:
                if q%costs.lot_size:
                    raise ValueError('lots')
                if p['shares']==0:
                    if fill['reason']!='entry':
                        raise ValueError('initial reason')
                    p.update(entry_date=day,invested=0.,gross_bought=0.,proceeds=0.,peak=0.,trim_filled=False)
                    p['entry_price']=price*float(bar.continuous_close)/float(bar.close)
                elif not str(fill['reason']).startswith('d50_add_'):
                    raise ValueError('unexpected repeated initial buy')
                p['last_buy']=day;p['shares']+=q;p['cost']+=debit
                p['last_fill_anchor']=price*float(bar.continuous_close)/float(bar.close)
                p['invested']+=debit;p['gross_bought']+=q*price;cash-=debit
            else:
                if q>p['shares'] or day<=p['last_buy']:
                    raise ValueError('sell shares/T+1')
                p['cost']*=1-q/p['shares'];p['shares']-=q
                proceeds=q*price-fees.total;cash+=proceeds;p['proceeds']+=proceeds
                if str(fill['reason']).startswith('d50_trim_'):
                    p['trim_filled']=True
                if p['shares']==0:
                    pnl=p['proceeds']-p['invested']
                    closed.append(dict(ts_code=code,entry_date=p['entry_date'],exit_date=day,
                        net_pnl=round(pnl,2),return_pct=round(100*pnl/p['gross_bought'],4)))
        value=0.
        for code,p in positions.items():
            if p['shares']<=0:
                continue
            if (code,day) in quote.index:
                price=float(quote.loc[(code,day),'close'])
                if np.isfinite(price) and price>0:
                    last[code]=price
            value+=p['shares']*last.get(code,0.)
        saved=curve.loc[curve.trade_date.eq(day)].iloc[0]
        if abs(cash+value-float(nav))>1e-5 or abs(value-float(saved.market_value))>1e-5:
            raise ValueError('economic equity reconstruction '+day)
        for row in sg.get(day,[]):
            p=positions[row['ts_code']]
            age=int(quote.loc[(row['ts_code'],day),'ordinal'])-int(quote.loc[(row['ts_code'],p['entry_date']),'ordinal'])+1
            if row['entry_date']!=p['entry_date'] or row['age']!=age:
                raise ValueError('original holding clock')
            if row['total_shares']!=p['shares'] or abs(row['cost_amount']-p['cost'])>1e-7:
                raise ValueError('shares/cost')
            if abs(row['cumulative_buy_cost']-p['invested'])>1e-7:
                raise ValueError('actual cumulative buys')
            p['peak']=max(p['peak'],float(quote.loc[(row['ts_code'],day),'continuous_close']))
            if not np.allclose([row['peak'],row['entry_price'],row['last_fill_anchor']],
                    [p['peak'],p['entry_price'],p['last_fill_anchor']],rtol=0,atol=1e-8):
                raise ValueError('causal peak / price anchors')
            if bool(row['trim_filled'])!=p['trim_filled']:
                raise ValueError('actual trim state')
            checked+=1
    if trades is not None:
        rebuilt=pd.DataFrame(closed);saved=trades.copy()
        for key in ('entry_date','exit_date'):
            saved[key]=saved[key].map(str)
        keys=['ts_code','entry_date','exit_date']
        joined=rebuilt.merge(saved,on=keys,suffixes=('_r','_s'),validate='one_to_one')
        if len(joined)!=len(saved) or len(joined)!=len(rebuilt):
            raise ValueError('closed episode count')
        for key in ('net_pnl','return_pct'):
            if not np.allclose(joined[key+'_r'],joined[key+'_s'],rtol=0,atol=1e-6):
                raise ValueError('closed cashflow pnl')
    return dict(fills=len(fills),equity_dates=len(curve),states=checked,
        independently_closed_episodes=len(closed),closing_equity=cash+value)


def validate_actions(samples,requests,initial,orders,attempts,curve,quotes,costs,mode,strong_dates):
    """Independent stage predicates, lot quantities, reservations and broker cash."""
    frames=[]
    for frame in (samples,requests,initial,orders,attempts,curve,quotes):
        frame=frame.copy()
        for key in ('trade_date','signal_date','entry_date','target_date'):
            if key in frame:
                frame[key]=frame[key].map(str)
        frames.append(frame)
    samples,requests,initial,orders,attempts,curve,quotes=frames
    strong_dates={str(x) for x in strong_dates}
    quote=quotes.set_index(['ts_code','trade_date'])
    capital=curve.set_index('trade_date')
    ordermap=orders.set_index('order_id')
    requestmap={(x.ts_code,x.entry_date,x.trade_date):x for x in requests.itertuples()}
    if len(requestmap)!=len(requests):
        raise ValueError('duplicate daily action')
    initial_weights={'original10':.10,'half5':.05,'quarter25':.025,'time_equal':.0333,
        'time_front':.05,'time_back':.02,'atr_pyramid':.025,'r_pyramid':.05,'breakout':.05,
        'pullback':.05,'vol_target':.025,'profit_ladder':.05,'chandelier':.05,'trend_restore':.0333,'portfolio_taper':.05}
    timed={'time_equal':{3:.0333,6:.0334},'time_front':{3:.03,6:.02},'time_back':{3:.03,6:.05},
        'chandelier':{3:.03,6:.02},'trend_restore':{3:.0333,6:.0334},'portfolio_taper':{5:.05}}
    def reserve(q,close):
        if q<=0:
            return 0.
        price=round(float(close)*(1+costs.slippage_rate),4)
        fee=round(max(price*q*costs.commission_rate,costs.min_commission),2)+round(price*q*costs.transfer_fee_rate,2)
        return price*q*1.002+fee
    for x in initial.itertuples():
        expected=int(x.original_quantity*initial_weights[mode]/.10//costs.lot_size)*costs.lot_size
        if expected!=x.quantity or abs(x.signal_nav-float(capital.loc[x.signal_date,'equity']))>1e-6:
            raise ValueError('initial sizing source')
        if x.signal_date<curve.trade_date.max():
            if x.order_id not in ordermap.index or ordermap.loc[x.order_id,'quantity']!=x.quantity:
                raise ValueError('initial order missing')
    initial_by={str(k):v.to_dict('records') for k,v in initial.groupby('signal_date')} if len(initial) else {}
    used=set();seen=set();previous={};maxdd=0.;peaknav=0.
    daily_dd={}
    for row in curve.itertuples():
        peaknav=max(peaknav,row.equity)
        daily_dd[row.trade_date]=1-row.equity/peaknav
    for day,group in samples.groupby('trade_date',sort=True):
        prepaid=sum(reserve(x['quantity'],quote.loc[(x['ts_code'],day),'close']) for x in initial_by.get(day,[]))
        cash=float(capital.loc[day,'cash'])-prepaid
        for x in group.sort_values('ts_code').itertuples():
            key=(x.ts_code,x.entry_date,day);episode=(x.ts_code,x.entry_date)
            bar=quote.loc[(x.ts_code,day)];prior=previous.get(episode)
            if not np.allclose([x.initial_reserve,x.cash_available,x.equity,x.portfolio_drawdown],
                    [prepaid,max(cash,0.),capital.loc[day,'equity'],daily_dd[day]],rtol=0,atol=1e-6):
                raise ValueError('cash reservation / NAV / drawdown')
            if abs(x.initial_atr-float(quote.loc[(x.ts_code,x.signal_date),'atr14']))>1e-8:
                raise ValueError('initial known ATR')
            if bool(x.strong_only)!=(day in strong_dates):
                raise ValueError('market gate')
            if abs(x.signal_nav-float(capital.loc[x.signal_date,'equity']))>1e-6:
                raise ValueError('entry NAV anchor')
            if x.status=='requested':
                request=requestmap.get(key)
                stagekey=(*episode,x.stage)
                if request is None or stagekey in seen or x.exiting:
                    raise ValueError('request missing / repeated / original exit')
                seen.add(stagekey)
                close=float(bar.close);adjusted=float(bar.continuous_close)
                if x.side=='buy':
                    if x.strong_only or x.cohort_risk or not bool(bar.is_entry_eligible) or bool(bar.is_st_approx) or not bool(bar.is_tradable):
                        raise ValueError('add risk / eligibility gate')
                    if not x.mechanical and not (close>x.average_cost and adjusted>float(bar.ma5)):
                        raise ValueError('add profitability / MA5 gate')
                    left=min(.10*x.signal_nav-x.cost_amount,.15*x.signal_nav-x.cumulative_buy_cost)
                    notional=min(x.value,left,.10*x.equity-x.total_shares*close)
                    if abs(x.max_notional-notional)>1e-6:
                        raise ValueError('position budget')
                    price=round(close*(1+costs.slippage_rate),4)
                    q=int(max(notional,0.)/price//costs.lot_size)*costs.lot_size
                    while q and reserve(q,close)>min(max(cash,0.),left)+1e-9:
                        q-=costs.lot_size
                    if q!=x.quantity or abs(x.reserve-reserve(q,close))>1e-6:
                        raise ValueError('buy reserve quantity')
                    cash-=reserve(q,close)
                else:
                    fraction=.25 if x.stage.startswith('profit') else .5
                    # Pending stock rights cannot be sold before listing. The
                    # submitted quantity is capped to listed shares by provider;
                    # exact listed balance is separately in the broker journal.
                    if x.stage.startswith('vol'):
                        q=int(x.value/close)//costs.lot_size*costs.lot_size
                    else:
                        q=int(x.total_shares*fraction)//costs.lot_size*costs.lot_size
                    if x.quantity>q or x.quantity<=0 or x.quantity%costs.lot_size:
                        raise ValueError('trim quantity')
                if request.quantity!=x.quantity or request.stage!=x.stage or request.persistent:
                    raise ValueError('saved request quantity/stage')
                if day<curve.trade_date.max():
                    if request.order_id not in ordermap.index:
                        raise ValueError('scheduled action missing')
                    order=ordermap.loc[request.order_id]
                    if order.quantity!=x.quantity or order.persistent or order.price_field!='open' or order.signal_date!=day:
                        raise ValueError('scheduled action fields')
                gain=adjusted/x.entry_price-1
                if x.stage.startswith('time'):
                    at=int(x.stage[4:])
                    if x.age!=at or abs(x.value-timed[mode][at]*x.signal_nav)>1e-6:
                        raise ValueError('fixed tranche trigger')
                elif x.stage.startswith('atr'):
                    if not (3<=x.age<=19 and adjusted>=x.last_fill_anchor+.5*x.initial_atr and x.initial_atr>0):
                        raise ValueError('ATR pyramid trigger')
                elif x.stage in ('r1','r2','profit_add'):
                    threshold=.07 if x.stage=='r2' else .035
                    if gain<threshold or not 3<=x.age<=19:
                        raise ValueError('R pyramid trigger')
                elif x.stage in ('profit1','profit2'):
                    if gain<(.07 if x.stage=='profit1' else .14):
                        raise ValueError('profit tier trigger')
                elif x.stage=='breakout':
                    if not (3<=x.age<=10 and adjusted>float(bar.prior_close10_high)):
                        raise ValueError('prior-only breakout')
                elif x.stage=='pullback':
                    if not (3<=x.age<=10 and x.pullback_seen and adjusted>bar.ma5 and prior is not None
                            and prior.adjusted_close<=quote.loc[(x.ts_code,prior.trade_date),'ma5']):
                        raise ValueError('pullback fresh reclaim')
                elif x.stage.startswith('vol'):
                    target=float(np.clip(.005/(2*float(bar.atr14)/adjusted),.025,.10))*x.equity
                    if x.age not in (3,6,9,12,15) or abs(x.value-abs(target-x.total_shares*close))>1e-6:
                        raise ValueError('volatility target')
                elif x.stage=='chandelier':
                    if adjusted>x.peak-3*float(bar.atr14):
                        raise ValueError('chandelier trigger')
                elif x.stage=='trend_cut':
                    if prior is None or adjusted>=bar.ma20 or prior.adjusted_close>=quote.loc[(x.ts_code,prior.trade_date),'ma20']:
                        raise ValueError('two-day trend cut')
                elif x.stage=='taper':
                    if x.portfolio_drawdown<.05:
                        raise ValueError('portfolio drawdown trigger')
                elif x.stage=='restore':
                    if not x.trim_filled:
                        raise ValueError('restore without actual cut')
                    if mode=='trend_restore' and (prior is None or adjusted<=bar.ma20 or prior.adjusted_close<=quote.loc[(x.ts_code,prior.trade_date),'ma20']):
                        raise ValueError('two-day trend restoration')
                else:
                    raise ValueError('unregistered stage')
                used.add(key)
            previous[episode]=x
    if used!=set(requestmap):
        raise ValueError('request/sample set mismatch')
    for x in attempts.itertuples():
        if x.cash_before< -1e-6 or x.cash_after< -1e-6 or x.trade_date<=x.signal_date:
            raise ValueError('free cash / next-open')
        if x.filled_quantity:
            bar=quote.loc[(x.ts_code,x.trade_date)]
            side=OrderSide(x.side);price=costs.fill_price(side,float(bar.open))
            delta=(1 if side==OrderSide.SELL else -1)*price*x.filled_quantity-costs.costs(side,price,x.filled_quantity).total
            if abs(x.cash_after-x.cash_before-delta)>1e-6:
                raise ValueError('broker cash journal')
        elif abs(x.cash_after-x.cash_before)>1e-6:
            raise ValueError('rejection moved cash')
    return dict(requests=len(requests),states=len(samples),attempts=len(attempts),initial_orders=len(initial))


def opening_diagnostics(samples,requests,fills,curve,quotes):
    """Re-mark actual post-fill holdings at opening quotes; no retroactive caps."""
    frames=[]
    for frame in (samples,requests,fills,curve,quotes):
        frame=frame.copy()
        for key in ('trade_date','entry_date'):
            if key in frame:
                frame[key]=frame[key].map(str)
        frames.append(frame)
    samples,requests,fills,curve,quotes=frames
    added=fills.loc[fills.reason.str.startswith('d50_add_')]
    if added.empty:
        return pd.DataFrame(columns=['ts_code','trade_date','opening_position_exposure','plan_cost_exceeded'])
    snapshots=samples.set_index(['ts_code','trade_date'])
    requestmap=requests.set_index('order_id')
    capital=curve.set_index('trade_date')
    price=quotes.set_index(['ts_code','trade_date'])
    changes={}
    for day,g in samples.groupby('trade_date'):
        change=0.
        for x in g.itertuples():
            bar=price.loc[(x.ts_code,day)]
            if not np.isfinite(bar.open) or bar.open<=0:
                change=np.nan;break
            change+=x.total_shares*(float(bar.open)-float(bar.close))
        changes[day]=change
    rows=[]
    for f in added.itertuples():
        x=snapshots.loc[(f.ts_code,f.trade_date)];request=requestmap.loc[f.order_id]
        nav=float(capital.loc[f.trade_date,'equity'])+changes[f.trade_date]
        raw_open=float(price.loc[(f.ts_code,f.trade_date),'open'])
        rows.append(dict(ts_code=f.ts_code,trade_date=f.trade_date,entry_date=x.entry_date,order_id=f.order_id,
            opening_position_exposure=float(x.total_shares*raw_open/nav) if np.isfinite(nav) and nav>0 else np.nan,
            open_gap=float(raw_open/request.raw_close-1),actual_buy_cost=float(f.quantity*f.price+f.commission+f.transfer_fee+f.stamp_duty),
            max_signal_notional=float(request.max_notional),plan_cost_exceeded=bool(x.cost_amount>.10*x.signal_nav+1e-8),
            cumulative_turnover_limit_exceeded=bool(x.cumulative_buy_cost>.15*x.signal_nav+1e-8)))
    return pd.DataFrame(rows)


def independent_period(curve,lo,hi):
    dates=pd.to_datetime(curve.trade_date)
    selected=[i for i,day in enumerate(dates) if lo<=day.year<=hi]
    if not selected:
        raise ValueError('empty period')
    values=curve.equity.iloc[max(0,selected[0]-1):selected[-1]+1].to_numpy(float)
    returns=values[1:]/values[:-1]-1
    high=values[0];dd=0.
    for value in values:
        high=max(high,value);dd=max(dd,1-value/high)
    annual=float((values[-1]/values[0])**(252/len(returns))-1)
    count=max(1,int(np.ceil(len(returns)/20)))
    return dict(annualized_return=annual,max_drawdown=dd,total_return=float(values[-1]/values[0]-1),
        calmar=annual/dd if dd else np.nan,annualized_volatility=float(np.std(returns,ddof=1)*np.sqrt(252)),
        expected_shortfall5=float(sum(sorted(returns)[:count])/count),return_days=len(returns))


def review():
    from pathlib import Path
    from core.quant.research import strategy_one_d33_rank as r
    from core.quant.research.strategy_one_d50 import OUTPUT,D46,D48,POLICIES,MODES,account_path,read_json,read_csv,verify_completed
    from core.quant.research.execution_budget_review import verify_archive,validate_intervals
    from core.quant.engine.costs import CostModel
    if (OUTPUT/'manifest.json').exists():
        print('[D50] immutable archive verified',verify_archive(OUTPUT));return
    registry=read_json(OUTPUT/'trial_registry.json')
    for family in ('code','sources','dependencies'):
        for path,digest in registry[family].items():
            if r._sha256(Path(path))!=digest:
                raise ValueError('D50 source drift: '+path)
    if r._sha256(OUTPUT/'SPEC.md')!=registry['spec']:
        raise ValueError('D50 spec drift')
    quotes=pd.read_parquet(OUTPUT/'audit_quotes.parquet')
    table=pd.read_csv(OUTPUT/'comparison.csv')
    if set(table.candidate_id)!=set(registry['trials']) or len(table)!=120:
        raise ValueError('D50 full registered comparison')
    strong=set(read_json(OUTPUT/'strong_dates.json'))
    curves={};checks={};opening=[];failed=[]
    years={'background':(2016,2026),'full':(2021,2026),'2021-2024':(2021,2024),'2025-2026':(2025,2026)}
    for name in registry['trials']:
        folder=OUTPUT/name
        if not verify_completed(folder,registry['identity']):
            raise ValueError('incomplete registered account')
        path=account_path(name)
        reused=(folder/'source.json').exists()
        if reused:
            for file,digest in read_json(folder/'source.json')['files'].items():
                if r._sha256(path/file)!=digest:
                    raise ValueError('D50 reused file drift')
        fills,orders,curve,trades,exp=[pd.read_csv(path/(file+'.csv')) for file in ('fills','orders','equity','trades','exposures')]
        actions=read_csv(path/'corporate_actions.csv',('ts_code','effective_date','cash_amount','stock_shares'))
        mode=name.split('_slip')[0]
        costs=CostModel.from_dict(read_json(path/'audit.json')['costs'])
        codes=set(orders.ts_code)|set(fills.ts_code)
        part=quotes.loc[quotes.ts_code.isin(codes)]
        samples=pd.DataFrame() if reused else pd.read_parquet(path/'samples.parquet')
        check=dict(ledger=validate_ledger(fills,actions,samples,curve,part,costs,trades))
        if not reused:
            requests=read_csv(path/'requests.csv',('ts_code','entry_date','trade_date','order_id'))
            initial=read_csv(path/'initial_orders.csv')
            attempts=read_csv(path/'attempts.csv')
            check['actions']=validate_actions(samples,requests,initial,orders,attempts,curve,part,costs,mode,strong)
            diagnostic=opening_diagnostics(samples,requests,fills,curve,part)
            if len(diagnostic):
                diagnostic.insert(0,'candidate_id',name);opening.append(diagnostic)
            failed.extend(dict(candidate_id=name,**x) for x in requests.loc[~requests.order_id.isin(fills.order_id)].to_dict('records'))
        if name=='half5_slip10':
            old=pd.read_csv(D46/'d23_half_none/equity.csv')
            pd.testing.assert_frame_equal(curve,old,check_dtype=False,rtol=0,atol=1e-7)
            check['prior_half_control_parity']=True
        for row in table.loc[table.candidate_id.eq(name)].itertuples():
            lo,hi=years[row.period]
            for field,value in independent_period(curve,lo,hi).items():
                if not np.isclose(value,getattr(row,field),rtol=0,atol=1e-10,equal_nan=True):
                    raise ValueError('D50 period metric '+field)
            selected=exp.loc[pd.to_datetime(exp.trade_date).dt.year.between(lo,hi)]
            if abs(selected.exposure.mean()-row.average_exposure)>1e-10:
                raise ValueError('D50 average exposure')
            fs=fills.loc[pd.to_datetime(fills.trade_date).dt.year.between(lo,hi)]
            if len(fs.loc[fs.reason.str.startswith('d50_add_')])!=row.actual_adds or len(fs.loc[fs.reason.str.startswith('d50_trim_')])!=row.actual_trims:
                raise ValueError('D50 filled action counts')
        idx=np.flatnonzero(pd.to_datetime(curve.trade_date).dt.year.ge(2021))
        curves[name]=curve.iloc[idx[0]-1:].reset_index(drop=True)
        checks[name]=check
        print('[D50 review]',name,check['ledger'],flush=True)
    intervals=pd.read_csv(OUTPUT/'intervals.csv')
    if len(intervals)!=72:
        raise ValueError('D50 declared inference family')
    rebuilt_intervals=validate_intervals(intervals,curves)
    indexed=table.set_index(['candidate_id','period']);gates=read_json(OUTPUT/'observation_gates.json')
    for mode in POLICIES:
        expected={}
        for bp in (10,20):
            a=indexed.loc[(f'{mode}_slip{bp}','full')];b=indexed.loc[(f'half5_slip{bp}','full')]
            final=indexed.loc[(f'{mode}_slip{bp}','2025-2026')]
            expected.update({f'{bp}_'+key:bool(value) for key,value in dict(cagr10=a.annualized_return>=.10,
                dd15=a.max_drawdown<=.15,tail_not_worse=a.expected_shortfall5>=b.expected_shortfall5,
                calmar_not_worse=a.calmar>=b.calmar,final_positive=final.total_return>0,
                enough_actions=a.actual_adds+a.actual_trims>=50).items()})
        if gates[mode]['checks']!=expected or gates[mode]['conservative_observation']!=all(expected.values()) or gates[mode]['formal_upgrade']:
            raise ValueError('D50 risk gates')
    if opening:
        pd.concat(opening,ignore_index=True).to_csv(OUTPUT/'opening_exposures.csv',index=False)
    pd.DataFrame(failed).to_csv(OUTPUT/'unfilled_actions.csv',index=False)
    r._write_json(OUTPUT/'independent_review.json',dict(status='passed',accounts=checks,
        independently_rebuilt_intervals=rebuilt_intervals,prior_d48=verify_archive(D48),
        review_code_sha256=r._sha256(Path(__file__)),
        limitations=['all historical observations previously seen; no new OOS',
            'allocation experiments alter subsequent opportunities and exposure',
            'economic receivables are not spendable cash; broker cash checked separately',
            'partial-sell exact listed-share cap tested in engine; archive audit uses conservative total-share ceiling']))


def seal_archive():
    from pathlib import Path
    import xml.etree.ElementTree as ET
    from core.quant.research import strategy_one_d33_rank as r
    from core.quant.research.strategy_one_d50 import OUTPUT,read_json,account_path
    from core.quant.research.execution_budget_review import verify_archive
    if (OUTPUT/'manifest.json').exists():
        print('[D50] immutable archive verified',verify_archive(OUTPUT));return
    registry=read_json(OUTPUT/'trial_registry.json');checked=read_json(OUTPUT/'independent_review.json')
    if checked['status']!='passed' or len(checked['accounts'])!=30 or checked['independently_rebuilt_intervals']!=72:
        raise ValueError('D50 review incomplete')
    if checked['review_code_sha256']!=r._sha256(Path(__file__)):
        raise ValueError('D50 review code changed')
    suites=list(ET.parse(OUTPUT/'regression.xml').getroot().iter('testsuite'))
    if not suites or any(int(x.get('failures',0))+int(x.get('errors',0)) for x in suites):
        raise ValueError('D50 regression failed')
    report=Path('docs/quant/strategies/strategy-01-double5-cash-value-breadth/scaling-catalog-findings-2026-10-18.md')
    if not report.exists() or not (OUTPUT/'README.md').exists():
        raise ValueError('D50 findings missing')
    sources=dict(registry['sources'],**registry['dependencies'])
    for file in [report,Path('tests/quant/research/test_scaling_catalog.py'),
            Path('core/quant/research/budgeted_add.py'),Path('core/quant/research/execution_budget.py'),
            Path('core/quant/research/startup_risk_policy.py'),Path('core/quant/engine/broker.py'),
            Path('core/quant/research/exposure_matched_add_review.py'),Path('core/quant/research/exposure_matched_add.py'),
            Path('core/quant/research/execution_budget_review.py')]:
        sources[str(file)]=r._sha256(file)
    for name in registry['trials']:
        pointer=OUTPUT/name/'source.json'
        if pointer.exists():
            for file in account_path(name).iterdir():
                if file.is_file():
                    sources[str(file)]=r._sha256(file)
    code=dict(registry['code']);code[str(Path(__file__))]=r._sha256(Path(__file__))
    r._write_json(OUTPUT/'manifest.json',dict(status='completed_research_not_promoted',formal_strategy='unchanged D23/v3',
        identity=registry['identity'],new_accounts=28,reused_accounts=2,
        output_hashes={p.relative_to(OUTPUT).as_posix():r._sha256(p) for p in OUTPUT.rglob('*') if p.is_file() and p.name!='manifest.json'},
        source_hashes=sources,code_hashes=code,regression_tests=sum(int(x.get('tests',0)) for x in suites)))
    print('[D50] archive sealed',verify_archive(OUTPUT),flush=True)


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--seal',action='store_true')
    seal_archive() if parser.parse_args().seal else review()
