"""Frozen D34 industry ranks and past-realized annual ridge model."""
import pandas as pd
from core.quant.research.executable_labels import executable_train
from core.quant.research.executable_rank import date_weighted_ridge

FACTORS = ['industry_excess_return_5d','industry_excess_return_20d',
    'industry_excess_return_60d','industry_above_ma20_ratio',
    'industry_amount_share_change_20d','industry_new_high_minus_low_ratio',
    'positive_excess_days_10d','industry_volume_up_breadth']


def fixed_scores(frame):
    scores = pd.DataFrame(index=frame.index)
    for name,column,ascending in [('low_new_high','industry_new_high_minus_low_ratio',False),
                                  ('strong60','industry_excess_return_60d',True)]:
        pct=frame.groupby('trade_date')[column].rank(pct=True,ascending=ascending).fillna(.5)
        scores[name]=.75*frame.rank_score+.25*pct
    return scores


def learned_scores(frame):
    transformed=frame.copy()
    for c in FACTORS:
        transformed[c]=frame.groupby('trade_date')[c].rank(pct=True).fillna(.5)
    scores=frame.rank_score.copy();audit=[]
    years=pd.to_datetime(frame.trade_date).dt.year
    for year in sorted(years.unique()):
        if year<2021: continue
        train=executable_train(transformed,pd.Timestamp(f'{year}-01-01'))
        test=transformed.loc[years.eq(year)]
        if len(train)<100: raise ValueError('insufficient realized training episodes')
        train['target']=.5*train.label_net_return.gt(0).astype(float)+.5*train.label_net_return.clip(-.2,.3)
        prediction,model=date_weighted_ridge(train,test,FACTORS,'target',return_model=True)
        pct=pd.Series(prediction,index=test.index).groupby(test.trade_date).rank(pct=True)
        scores.loc[test.index]=.75*frame.loc[test.index,'rank_score']+.25*pct
        audit.append(dict(test_year=int(year),training_rows=len(train),
            max_label_date=str(train.label_date.max().date()),model=model))
    return scores,audit
