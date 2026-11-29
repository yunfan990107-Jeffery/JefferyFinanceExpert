import pandas as pd
import pytest

from core.quant.research.executable_labels import attach_executable_labels, executable_train


def inputs():
    panel=pd.DataFrame(dict(ts_code=['A']*4,trade_date=pd.to_datetime(['2020-01-02','2020-01-05','2020-01-10','2020-01-15']),label=[.1]*4))
    orders=pd.DataFrame([
        dict(order_id='one',ts_code='A',side='buy',signal_date='2020-01-02'),
        dict(order_id='two',ts_code='A',side='buy',signal_date='2020-01-10'),
        dict(order_id='three',ts_code='A',side='buy',signal_date='2020-01-15'),
    ])
    fills=pd.DataFrame([
        dict(order_id='one',ts_code='A',side='buy',trade_date='2020-01-03'),
        dict(order_id='two',ts_code='A',side='buy',trade_date='2020-01-11'),
    ])
    trades=pd.DataFrame([dict(ts_code='A',signal_date='2020-01-02',entry_date='2020-01-03',
        exit_date='2020-01-10',entry_order_id='one',return_pct=-7.5)])
    return panel,trades,orders,fills


def test_held_signal_does_not_inherit_trade_return():
    result=attach_executable_labels(*inputs())
    assert result.label_status.tolist()==['closed','blocked_by_position','open','unfilled']
    assert result.label_net_return.iloc[0]==-.075
    assert result.label_net_return.iloc[1:].isna().all()
    assert pd.isna(result.episode_id.iloc[1])
    assert result.proxy_label.eq(.1).all()


def test_training_requires_final_realized_exit_before_cutoff():
    frame=attach_executable_labels(*inputs())
    assert executable_train(frame,pd.Timestamp('2020-01-10')).empty
    assert len(executable_train(frame,pd.Timestamp('2020-01-11')))==1


def test_closed_trade_must_reference_its_actual_buy_order():
    panel,trades,orders,fills=inputs()
    trades.loc[0,'signal_date']='2020-01-05'
    with pytest.raises(ValueError,match='origin'):
        attach_executable_labels(panel,trades,orders,fills)


def test_same_stock_overlapping_episodes_are_rejected():
    panel,trades,orders,fills=inputs()
    trades.loc[0,'exit_date']='2020-01-12'
    with pytest.raises(ValueError,match='overlap'):
        attach_executable_labels(panel,trades,orders,fills)


def test_duplicate_candidate_keys_are_rejected():
    panel,trades,orders,fills=inputs()
    with pytest.raises(ValueError,match='duplicate'):
        attach_executable_labels(pd.concat([panel,panel.iloc[:1]]),trades,orders,fills)


def test_missing_trade_label_is_not_a_loss_or_negative_training_example():
    result=attach_executable_labels(*inputs())
    assert result.loc[result.label_status.ne('closed'),'label_win'].isna().all()
    assert result.label_win.iloc[0]==0
