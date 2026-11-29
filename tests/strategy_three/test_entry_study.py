import importlib
import pandas as pd
import pytest


def module():
    try:
        return importlib.import_module('core.strategy_three.entry_study')
    except ModuleNotFoundError:
        pytest.fail('entry policy runner not implemented')


def test_filter_before_actual_holding_dedup_recovers_previously_skipped_signal():
    m=module()
    from tests.strategy_three.test_exit_replay import engine
    from tests.strategy_two.test_execution import sample
    bars=sample(70)
    bars['legacy_v2']=False; bars.loc[[0,5,25],'legacy_v2']=True
    bars['cash_hit']=True; bars.loc[0,'cash_hit']=False
    bars['market_hit']=True
    replay=engine(bars)
    base,count=m.replay_signals(replay,bars,'strict_plus_v2','baseline','fixed20',bars.trade_date.iloc[-2])
    cash,other=m.replay_signals(replay,bars,'strict_plus_v2','cash','fixed20',bars.trade_date.iloc[-2])
    assert [e['signal_date'] for e in base]==list(bars.trade_date.iloc[[0,25]])
    assert [e['signal_date'] for e in cash]==[bars.trade_date.iloc[5]]
    assert count==dict(raw_signals=3,held_skips=1,attempts=2)
    assert other==dict(raw_signals=2,held_skips=1,attempts=1)


def test_rejected_entry_does_not_lock_later_signal():
    m=module()
    from tests.strategy_three.test_exit_replay import engine
    from tests.strategy_two.test_execution import sample
    bars=sample(50)
    bars['legacy_v2']=False;bars.loc[[0,2],'legacy_v2']=True
    bars['cash_hit']=bars['market_hit']=True
    bars.loc[1,'is_suspended']=True
    events,counts=m.replay_signals(engine(bars),bars,'strict_plus_v2','baseline','fixed20',bars.trade_date.iloc[-2])
    assert len(events)==2 and events[0]['status']=='rejected' and events[1]['status']=='closed'
    assert counts['held_skips']==0


def test_pairing_requires_all_three_controls_and_retains_failed_matches():
    m=module()
    from tests.strategy_three.test_profit_study import inputs
    _,base,_,_=inputs()
    targets=base.loc[base.policy.eq('fixed20')].copy().assign(group='baseline')
    links=targets[['cohort','ts_code','signal_date','group']].rename(columns={'signal_date':'trade_date'})
    links['matched']=True
    for i in range(3): links[f'control_{i}']=f'peer{i}'
    controls=[]
    for r in targets.itertuples(index=False):
        for i in range(3):
            controls.append(dict(ts_code=f'peer{i}',signal_date=r.signal_date,policy='fixed20',
                status='closed',return_10=.01,return_20=.008,mark_return_10=.01,mark_return_20=.008))
    controls=pd.DataFrame(controls).drop_duplicates(['ts_code','signal_date','policy'])
    paired=m.pair_events(targets,links,controls)
    assert len(paired)==2 and paired.increment_10.notna().all()
    assert (paired.control_10==.01).all()
    incomplete=m.pair_events(targets,links,controls.iloc[:-1])
    assert incomplete.increment_10.isna().all() and len(incomplete)==2


def test_sixteen_rows_and_fifty_test_family_include_baselines_and_all_groups():
    m=module()
    from tests.strategy_three.test_exit_replay import engine
    from tests.strategy_two.test_execution import sample
    from core.strategy_three.profit_rules import ProfitReplay
    old=engine(sample(80));new=ProfitReplay(old.frame,old.calendar,entry_notional=10_000)
    targets=[];links=[]
    for cohort in ('strict_plus_v2','strict_four'):
        for group in ('baseline','cash','market','joint'):
            for policy,replay in [('fixed20',old),('pure_flight60',new)]:
                targets.append(dict(cohort=cohort,group=group,**replay.event_policy(old.calendar[0],policy)))
            links.append(dict(cohort=cohort,group=group,ts_code=old.code,trade_date=old.calendar[0],
                              matched=True,control_0='peer0',control_1='peer1',control_2='peer2'))
    controls=[]
    for policy in ('fixed20','pure_flight60'):
        for i in range(3):
            controls.append(dict(ts_code=f'peer{i}',signal_date=old.calendar[0],policy=policy,status='closed',
                return_10=.01,return_20=.008,mark_return_10=.01,mark_return_20=.008))
    prior=pd.DataFrame([dict(cohort='old',policy=f'old{i}',p_value=1.) for i in range(34)])
    summary,annual,paired,family=m.analyze(pd.DataFrame(targets),pd.DataFrame(links),pd.DataFrame(controls),old.calendar,prior)
    assert len(summary)==16 and len(annual)==176 and len(family)==50 and len(paired)==16
    assert not summary.candidate_pass.any() and (summary.increment_10<0).all()
    assert family.policy.iloc[:34].tolist()==prior.policy.tolist()
