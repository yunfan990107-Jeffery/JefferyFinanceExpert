import numpy as np
import pandas as pd

from core.quant.research.executable_rank import date_weighted_ridge, walk_forward_executable


def test_score_join_accepts_date_and_timestamp_without_mutating_execution_dates():
    from datetime import date
    from core.quant.research.executable_rank import align_scores
    ranked=pd.DataFrame(dict(ts_code=['A','B'],trade_date=[date(2020,1,1)]*2))
    labels=pd.DataFrame(dict(ts_code=['B','A'],trade_date=pd.to_datetime(['2020-01-01']*2)))
    np.testing.assert_allclose(align_scores(ranked,labels,pd.Series([.2,.1])),[.1,.2])
    assert type(ranked.trade_date.iloc[0]) is date


def test_date_balanced_fit_is_invariant_to_repeated_same_date_samples():
    train=pd.DataFrame(dict(trade_date=['a','b','c'],f_x=[0.,1.,2.],target=[0.,1.,0.]))
    test=train.copy()
    a=date_weighted_ridge(train,test,['f_x'],'target')
    repeated=pd.concat([train,train.iloc[[0,0]]],ignore_index=True)
    b=date_weighted_ridge(repeated,test,['f_x'],'target')
    np.testing.assert_allclose(a,b)


def test_future_realized_labels_cannot_change_prior_year_predictions():
    dates=pd.date_range('2018-01-01',periods=1500)
    frame=pd.DataFrame(dict(trade_date=dates,f_x=np.sin(np.arange(1500)),rank_score=.5,
        label_status='closed',label_date=dates+pd.Timedelta(days=25),label_net_return=np.cos(np.arange(1500))*.1))
    a,_=walk_forward_executable(frame,['f_x'])
    modified=frame.copy()
    modified.loc[modified.trade_date.dt.year.ge(2021),'label_net_return']=100
    b,_=walk_forward_executable(modified,['f_x'])
    np.testing.assert_allclose(a.loc[dates.year==2021],b.loc[dates.year==2021])
    assert a.loc[dates.year<2021].eq(.5).all().all()


def test_open_and_blocked_candidates_never_enter_model_training():
    dates=pd.date_range('2018-01-01',periods=1500)
    frame=pd.DataFrame(dict(trade_date=dates,f_x=np.sin(np.arange(1500)),rank_score=.5,
        label_status='closed',label_date=dates+pd.Timedelta(days=25),label_net_return=.01))
    frame.loc[:20,'label_status']='blocked_by_position'
    _,audit=walk_forward_executable(frame,['f_x'])
    assert audit[0]['training_rows']==len(frame[(frame.label_status=='closed') & (frame.label_date<pd.Timestamp('2021-01-01'))])
