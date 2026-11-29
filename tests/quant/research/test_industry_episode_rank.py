import importlib
import pandas as pd


def test_missing_industry_is_neutral():
    m = importlib.import_module('core.quant.research.industry_episode_rank')
    f = pd.DataFrame(dict(trade_date=pd.to_datetime(['2020-01-01']*3),rank_score=[.4,.4,.4],
        industry_new_high_minus_low_ratio=[0,1,None],industry_excess_return_60d=[0,1,None]))
    scores = m.fixed_scores(f)
    assert scores.low_new_high.iloc[2] == .75*.4+.25*.5
    assert scores.low_new_high.iloc[0] > scores.low_new_high.iloc[1]
    assert scores.strong60.iloc[1] > scores.strong60.iloc[0]


def test_future_labels_cannot_change_past_industry_model():
    m = importlib.import_module('core.quant.research.industry_episode_rank')
    f = pd.DataFrame(dict(trade_date=pd.to_datetime(['2019-01-01']*120+['2021-01-04']*4),
        rank_score=[.5]*124,label_status=['closed']*124,
        label_date=pd.to_datetime(['2019-02-01']*120+['2022-01-01']*4),
        label_net_return=[.02,-.01]*62))
    for c in m.FACTORS: f[c]=list(range(120))+[1,2,3,4]
    a,audit=m.learned_scores(f)
    f.loc[120:,'label_net_return']=99
    b,_=m.learned_scores(f)
    pd.testing.assert_series_equal(a,b)
    assert audit[0]['max_label_date']=='2019-02-01'
