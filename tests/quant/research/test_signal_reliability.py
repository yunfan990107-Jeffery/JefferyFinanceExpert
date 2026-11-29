import importlib
import pandas as pd
import numpy as np
import pytest


def module():return importlib.import_module('core.quant.research.signal_reliability')


def source():
    events=pd.DataFrame(dict(episode_id=['e1','e2','e3','e4'],ts_code=['A','B','A','A'],
        maturity_date=['2020-01-03','2020-01-03','2020-01-06','2020-01-02'],
        status=['complete','complete','complete','censored'],economic_return_pct=[10.,-10.,20.,999.]))
    candidates=pd.DataFrame(dict(ts_code=['A','A','C'],trade_date=pd.to_datetime(['2020-01-03','2020-01-06','2020-01-06']),rank_score=[.7]*3))
    return candidates,events


def test_only_strictly_prior_mature_economic_events_enter_history():
    c,e=source();result=module().history_features(c,e)
    assert result.iloc[0].stock_n==0
    assert result.iloc[1].stock_n==1 and result.iloc[1].pool_n==2
    assert result.iloc[1].history_win==pytest.approx(11/21)
    assert result.iloc[1].history_mean==pytest.approx(.1/21)
    assert result.iloc[2].history_win==.5 and result.iloc[2].history_mean==0.


def test_future_outcome_does_not_change_past_features():
    c,e=source();original=module().history_features(c,e)
    e.loc[e.episode_id.eq('e3'),'economic_return_pct']=-999.
    changed=module().history_features(c,e)
    pd.testing.assert_frame_equal(original,changed)


def test_scores_keep_pre2021_unchanged_and_preserve_ties():
    frame=pd.DataFrame(dict(trade_date=pd.to_datetime(['2020-01-01','2021-01-01','2021-01-01']),
        rank_score=[.9,.8,.6],history_win=[.1,.5,.5],history_mean=[0.,0.,0.]))
    scores=module().reliability_scores(frame)
    assert scores.iloc[0].eq(.9).all()
    assert scores.iloc[1].history_win20-scores.iloc[2].history_win20==pytest.approx(.16)
