"""Frozen two-version paper journal. No broker, network, scheduler or LLM API.

Daily immutable inputs feed the existing D23/D51 providers and broker model.
Missing/late sessions halt an epoch; retrospective observations are separate.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, replace
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from core.quant.config import QuantSettings
from core.quant.contracts import OrderSide
from core.quant.data.repository import QuantRepository
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.engine.costs import CostModel
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.final_validation import DailyJournal, _timestamp, _digest, _exclusive_json
from core.quant.research.strategy_one_d23 import strategy_for_d23_variant, _candidate_strategy_payload
from core.quant.research.strategy_one_d19 import _prepare_candidates, apply_market_variant
from core.quant.research.strategy_one_d21 import build_rank_state, apply_ranking_variant
from core.quant.research.strategy_one_d31_rules import build_technical_state
from core.quant.research.strategy_one_d48 import build_provider as d23_provider
from core.quant.research.strategy_one_d51 import build_provider as ma_provider
from core.quant.research.execution_budget import BudgetAuditEngine
from core.quant.research.scaling_catalog import ScalingEngine
from core.quant.research.strategy_one_forward import build_forward_candidates

TZ=ZoneInfo('Asia/Shanghai')
DEFAULT_JOURNAL=Path('data/quant/paper/strategy-one-final-d56-v2')
FROZEN_MANIFEST=Path('research/backtests/2026-09-22-d23-recent-cohort-risk/manifest.json')


def clean(value):
    if isinstance(value,dict): return {str(k):clean(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)): return [clean(v) for v in value]
    if isinstance(value,(date,datetime)): return value.isoformat()
    if isinstance(value,np.generic): return clean(value.item())
    if isinstance(value,float) and not np.isfinite(value): return None
    return value


def readiness(repo,day):
    latest=repo.data_version()
    dates=repo.load_trade_dates(day,day+timedelta(days=20))
    future=[d for d in dates if d>day]
    ready=latest>=day.strftime('%Y%m%d') and day in dates and bool(future)
    return dict(ready=ready,status='data_calendar_ready' if ready else 'waiting_for_data_or_calendar',
                latest_local_data=latest,signal_date=str(day),next_session=str(min(future)) if future else None)


def replay(version,bars,ranked,strong,actions,slippage_bp):
    if version not in ('D23','MA5_20'):
        raise ValueError('unauthorised paper version')
    dates=sorted(bars.trade_date.unique())
    if not dates: raise ValueError('no paper sessions')
    if bars.duplicated(['ts_code','trade_date']).any(): raise ValueError('duplicate paper bars')
    spec=strategy_for_d23_variant('recent_cohort_any_loss_cap5')
    prepared=(spec,bars,ranked,None,strong,CorporateActionBook(actions))
    costs=replace(CostModel.load_defaults(),slippage_rate=slippage_bp/10000)
    if version=='D23':
        provider,_=d23_provider(prepared,'baseline',costs)
        engine=BudgetAuditEngine(bars,1e6,costs,valuation_field='close',corporate_actions=prepared[5],cancelled=set())
    else:
        provider,_=ma_provider(prepared,'ma_cross',costs)
        engine=ScalingEngine(bars,1e6,costs,valuation_field='close',corporate_actions=prepared[5],cancelled=set(),observer=provider)
    captured={};peak=1e6;halted=False
    def capture(day,portfolio,market):
        nonlocal peak,halted
        orders=provider(day,portfolio,market)
        prices=provider.last_prices
        nav=portfolio.equity(prices);peak=max(peak,nav)
        halted |= 1-nav/peak >= (.25 if version=='D23' else .18)
        orders=[o for o in orders if not(halted and o.side==OrderSide.BUY)]
        # Capture BEFORE the engine drops final-day next-open orders. No
        # invented future bar is needed to create today's real instructions.
        serialized=[{k:v for k,v in asdict(o).items() if k!='target_date'} for o in orders]
        captured[day]=dict(orders=clean(serialized),cash=float(portfolio.cash),nav=float(nav),
            positions=clean([dict(ts_code=c,**asdict(p)) for c,p in sorted(portfolio.positions.items()) if p.total_shares>0]),
            risk_halted=bool(halted),drawdown=float(1-nav/peak))
        return orders
    r._reset_order_counter()
    result=engine.run(capture)
    by_order={o.order_id:o for o in result.orders}
    for day,row in captured.items():
        row['fills']=clean([asdict(f) for f in result.fills if f.trade_date==day])
        row['decisions']=clean([dict(order_id=x['order_id'],status=x['status'],reject_reason=x['reject_reason'],
                                      filled_quantity=x['filled_quantity']) for x in engine.attempts if x['trade_date']==day])
        if row['cash']< -1e-6: raise ValueError('negative paper cash')
        for fill in result.fills:
            if fill.trade_date==day and fill.trade_date<=by_order[r.original_order_id(fill.order_id)].signal_date:
                raise ValueError('paper fill precedes instruction')
    return captured


def append_replay(journal,history,bars,ranked,strong,actions,day,next_open,input_hashes,*,now=None):
    frozen,records,_=journal._read()
    recorded=_timestamp(now).astimezone(TZ)
    if recorded < datetime.combine(day,time(15,5),TZ):
        raise ValueError('daily close data cannot be recorded before 15:05')
    if recorded>=_timestamp(next_open): raise ValueError('recording deadline missed; observation only')
    if bars.trade_date.max()!=day or bars.trade_date.min()<date.fromisoformat(frozen['frozen_at'][:10]):
        raise ValueError('paper input range outside freeze/day')
    for version in ('D23','MA5_20'):
        paths=replay(version,bars,ranked,strong,actions,frozen['config'].get('slippage_bp',20))
        # Extend history only when every previously committed economic result
        # and instruction is reproduced. Do not recompute old signals from DB.
        previous=[x for x in records if x['version']==version]
        for record in previous:
            old=record['payload'];d=date.fromisoformat(old['signal_date'])
            if d not in paths or any(_digest(paths[d][key])!=_digest(old[key]) for key in paths[d]):
                raise ValueError('prior paper result drift')
        payload=dict(signal_date=str(day),next_open=next_open,input_hashes=input_hashes,status='complete',
            signals=clean(ranked.loc[ranked.trade_date.eq(day)&ranked.entry_hit].to_dict('records')),
            **paths[day])
        if any(x['payload']['signal_date']==str(day) for x in previous):
            continue  # recover a two-version partial append only after parity
        history[version]=journal.append(version,payload,now=recorded.isoformat())
    return journal.verify()


def append_observation(journal,bars,ranked,strong,actions,day,next_open,input_hashes,*,now=None):
    """Independent retrospective daily observation, never a simulated fill."""
    for version in ('D23','MA5_20'):
        proposal=replay(version,bars,ranked,strong,actions,20)[day]
        payload=dict(signal_date=str(day),next_open=next_open,input_hashes=input_hashes,status='complete',
            signals=clean(ranked.loc[ranked.trade_date.eq(day)&ranked.entry_hit].to_dict('records')),
            proposed_orders=proposal['orders'],orders=[],fills=[],positions=[],nav=1e6,cash=1e6,
            mode='retrospective_independent_daily_observation_not_account')
        journal.append(version,payload,now=now,backfill=True)
    return journal.verify()


def freeze(journal):
    runtime={str(p):r._sha256(p) for p in sorted(Path('core/quant').rglob('*.py'))}
    runtime['config/quant/defaults.json']=r._sha256(Path('config/quant/defaults.json'))
    spec=strategy_for_d23_variant('recent_cohort_any_loss_cap5')
    config=dict(versions=['D23','MA5_20'],slippage_bp=20,initial_cash_per_version=1e6,
        initial_positions=[],epoch_type='new_flat_paper_not_historical_account_continuation',
        actual_input_universe='historical_mainboard_approx_non_ST_at_signal_no_market_cap',
        fixed_exit_params=dict(r.FIXED_EXIT_PARAMS),
        market_gates=dict(ma60_low=.3113486779233738,ma60_mid=.45240184963500213,advancer=.7256424184445597),
        cash_value=dict(q_ocf_to_sales_positive=True,pb_positive=True,industry_book_yield_percentile_min=.8,
                        announcement_strictly_before_signal=True,max_announcement_age_days=550),
        start_policy='first_complete_timely_record_after_freeze; no skipped sessions once account starts',
        D23=_candidate_strategy_payload(spec,'recent_cohort_any_loss_cap5'),
        MA5_20=dict(source='D51 ma_cross',initial_weight=.05,add_weight=.05,min_age=1,max_age=19,
                    add_once=True,holding_clock_reset=False),
        runtime_hashes=runtime,minimum_signal_date=str(datetime.now(TZ).date()),
        incomplete_action='halt; never fabricate no-signal',late_action='separate observation; never backfill fills',
        risk_halt_drawdown=dict(D23=.25,MA5_20=.18),
        monitoring=dict(engineering_review='monthly',status_report_months=3,
                        performance_requires_independent_market_batches=True),
        automatic_ingestion=False,automatic_execution=False,live_orders=False)
    return journal.freeze(clean(config))


def verify_runtime(journal):
    frozen,_,_=journal._read()
    for path,digest in frozen['config']['runtime_hashes'].items():
        if not Path(path).is_file() or r._sha256(Path(path))!=digest:
            raise ValueError('frozen paper runtime drift: '+path)
    return frozen


def build_daily_inputs(settings,day,folder):
    """Materialize only today's signals/quotes; no realised-return labels."""
    folder=Path(folder)
    repo=QuantRepository(settings.db_path,read_only=True)
    try:
        status=readiness(repo,day)
        if not status['ready']: raise ValueError(status['status'])
        if day not in repo.completed_partition_dates(day,day) or day not in repo.completed_endpoint_dates('valuation_partition',day,day):
            raise ValueError('daily/valuation sync partitions incomplete')
        market=repo.load_market_states(day-timedelta(days=60),day,'market.v1')
        if day not in set(market.trade_date): raise ValueError('market context missing current session')
        codes=repo.mainboard_security_codes()
        history=repo.load_standard_bars(date(2015,1,1),day,codes)
        # No raw/action/signal value later than this signal date is used.
        actions=repo.load_corporate_actions(day-timedelta(days=730),day)
        actions=actions.loc[pd.to_datetime(actions.ann_date).dt.date.le(day)].copy()
    finally:
        repo.close()
    build_forward_candidates(settings=settings,frozen_manifest=FROZEN_MANIFEST,start=day,end=day,output=folder/'candidate_proof')
    candidates=pd.read_parquet(folder/'candidate_proof/candidates.parquet')
    candidates.trade_date=pd.to_datetime(candidates.trade_date).dt.date
    today=candidates.loc[candidates.trade_date.eq(day)].copy()
    if today.empty: raise ValueError('empty daily cross-section, not a proven no-signal')
    gated=apply_market_variant(_prepare_candidates(today,market),'union_low_mid_5slot')
    ranked=apply_ranking_variant(gated,build_rank_state(history,gated[['ts_code','trade_date']]),'ma_depth_20')
    state=build_technical_state(history)
    current=history.loc[history.trade_date.eq(day)].merge(state.loc[state.trade_date.eq(day)],on=['ts_code','trade_date'],validate='one_to_one')
    current['ind_ma']=current.ma_cross
    current.to_parquet(folder/'bars.parquet',index=False)
    ranked.to_parquet(folder/'ranked.parquet',index=False)
    actions.to_parquet(folder/'actions.parquet',index=False)
    payload=dict(signal_date=str(day),next_open=f"{status['next_session']}T09:30:00+08:00",
                 strong_only=bool(gated.strong_only_day.any()),no_outcome_labels_used=True,
                 source_database_version=status['latest_local_data'])
    _exclusive_json(folder/'context.json',payload)
    hashes={str(p.relative_to(folder)):r._sha256(p) for p in folder.rglob('*') if p.is_file()}
    _exclusive_json(folder/'inputs.json',dict(hashes=hashes))


def expected_sessions(repo,minimum,day,records):
    if day<minimum: raise ValueError('day precedes frozen minimum')
    if any(not x['prospective'] for x in records): raise ValueError('observations cannot enter paper account')
    prior=sorted({date.fromisoformat(x['payload']['signal_date']) for x in records})
    # Missing inputs before the first account record are not phantom cash NAV
    # history. Once started, however, a missed middle session must halt.
    first=prior[0] if prior else day
    expected=repo.load_trade_dates(first,day)
    if not expected or sorted(set(prior)|{day})!=expected:
        raise ValueError('missing paper session: halt epoch; late days are observations only')
    for version in ('D23','MA5_20'):
        committed={date.fromisoformat(x['payload']['signal_date']) for x in records if x['version']==version}
        if committed not in (set(expected[:-1]),set(expected)):
            raise ValueError('missing version session; only current-day partial append can recover')
    return expected


def daily(journal,settings,day):
    frozen=verify_runtime(journal)
    _,records,_=journal._read()
    current_time=datetime.now(TZ)
    repo=QuantRepository(settings.db_path,read_only=True)
    try:
        status=readiness(repo,day)
        if not status['ready']: return dict(status=status['status'],readiness=status,records_created=0)
        earliest=date.fromisoformat(frozen['config']['minimum_signal_date'])
        expected_sessions(repo,earliest,day,records)
        deadline=datetime.combine(date.fromisoformat(status['next_session']),time(9,30),TZ)
        if current_time>=deadline: raise ValueError('deadline missed; use separate observation')
        if current_time<datetime.combine(day,time(15,5),TZ): raise ValueError('daily close data not yet available')
    finally:
        repo.close()
    inputs=journal.folder/'inputs';target=inputs/str(day)
    if not (target/'inputs.json').exists():
        if target.exists() and any(target.iterdir()): raise ValueError('incomplete inputs preserved; inspect before retry')
        target.mkdir(parents=True,exist_ok=True)
        build_daily_inputs(settings,day,target)
    bars=[];ranked=[];actions=[];strong=set();hashes={};contexts={}
    for directory in sorted(inputs.iterdir()):
        if not directory.is_dir() or date.fromisoformat(directory.name)>day: continue
        identity=json.loads((directory/'inputs.json').read_text(encoding='utf-8'))
        for name,digest in identity['hashes'].items():
            if r._sha256(directory/name)!=digest: raise ValueError('daily input hash drift')
        hashes[directory.name]=r._sha256(directory/'inputs.json')
        bars.append(pd.read_parquet(directory/'bars.parquet'))
        ranked.append(pd.read_parquet(directory/'ranked.parquet'))
        actions.append(pd.read_parquet(directory/'actions.parquet'))
        context=json.loads((directory/'context.json').read_text(encoding='utf-8'))
        contexts[directory.name]=context
        if context['strong_only']: strong.add(date.fromisoformat(directory.name))
    for record in records:
        old=record['payload']['input_hashes']
        if any(hashes.get(k)!=v for k,v in old.items()): raise ValueError('prior input identity drift')
    action_frame=pd.concat(actions,ignore_index=True).drop_duplicates(['ts_code','record_date','ex_date'],keep='last')
    verify_runtime(journal)  # refuse code changes while a long input build ran
    return append_replay(journal,{},pd.concat(bars,ignore_index=True),pd.concat(ranked,ignore_index=True),
                         strong,action_frame,day,contexts[str(day)]['next_open'],hashes)


def observe(journal,settings,day):
    verify_runtime(journal)
    target=journal.folder/'observations'
    observations=DailyJournal(target)
    if not (target/'freeze.json').exists():
        observations.freeze(dict(versions=['D23','MA5_20'],epoch_type='observations_not_account'))
    folder=target/'inputs'/str(day)
    if folder.exists(): raise FileExistsError('observation input already exists; preserve it')
    folder.mkdir(parents=True)
    build_daily_inputs(settings,day,folder)
    identity=json.loads((folder/'inputs.json').read_text(encoding='utf-8'))
    if any(r._sha256(folder/name)!=digest for name,digest in identity['hashes'].items()):
        raise ValueError('observation input drift')
    context=json.loads((folder/'context.json').read_text(encoding='utf-8'))
    return append_observation(observations,pd.read_parquet(folder/'bars.parquet'),
        pd.read_parquet(folder/'ranked.parquet'),{day} if context['strong_only'] else set(),
        pd.read_parquet(folder/'actions.parquet'),day,context['next_open'],{str(day):r._sha256(folder/'inputs.json')})


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=['freeze','status','verify','daily','observe'])
    parser.add_argument('--journal',type=Path,default=DEFAULT_JOURNAL)
    parser.add_argument('--day',type=date.fromisoformat)
    args=parser.parse_args();journal=DailyJournal(args.journal)
    if args.command=='freeze':
        frozen=freeze(journal)
        result=dict(frozen_at=frozen['frozen_at'],sha256=frozen['sha256'],versions=frozen['config']['versions'],
                    folder=str(journal.folder),new_paper_account=True,live_orders=False)
    elif args.command=='verify': verify_runtime(journal);result=journal.verify()
    elif args.command=='daily': result=daily(journal,QuantSettings.from_env(),args.day or datetime.now(TZ).date())
    elif args.command=='observe': result=observe(journal,QuantSettings.from_env(),args.day or datetime.now(TZ).date())
    else:
        repo=QuantRepository(QuantSettings.from_env().db_path,read_only=True)
        try: result=readiness(repo,args.day or datetime.now(TZ).date())
        finally: repo.close()
        result.update(journal=journal.verify() if (journal.folder/'freeze.json').exists() else 'not_frozen')
    print(json.dumps(clean(result),ensure_ascii=False,indent=2,allow_nan=False))


if __name__=='__main__': main()
