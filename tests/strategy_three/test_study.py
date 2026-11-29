import pandas as pd
import pytest


def test_only_twelve_registered_policies_and_primary_are_fixed():
    from core.strategy_three.study import policy_specs, PRIMARY
    specs = policy_specs()
    assert len(specs) == 12
    assert len({row['id'] for row in specs}) == 12
    assert PRIMARY == 'wave_confirm_h10'
    assert {row['horizon'] for row in specs} == {10,20}
    assert all(row['exit_mode']=='fixed' for row in specs)


def test_metrics_never_count_reject_or_open_as_closed_losses():
    from core.strategy_three.study import metrics
    data = pd.DataFrame(dict(status=['closed','closed','rejected','open'],
        return_10=[.06,-.02,0.,float('nan')], return_20=[.058,-.022,0.,float('nan')],
        mark_return_10=[.06,-.02,0.,-.4], buy_debit_10=[1e5,1e5,0.,1e5],
        signal_date=pd.to_datetime(['2021-01-04']*4), holding_days=[10,10,0,200],
        ca_approx=[False]*4,holding_anomaly=[False]*4,unmodeled_action=[False]*4))
    row = metrics(data)
    assert row['closed_trades']==2 and row['win_rate']==.5
    assert row['mean_net_10']==pytest.approx(.02)
    assert row['profit_factor']==pytest.approx(3.)
    assert row['rejected']==1 and row['unclosed']==1
    assert row['mean_attempt_mark_10']==pytest.approx(-.09)


def test_summary_preserves_zero_signal_policies(tmp_path):
    from core.strategy_three.study import summarize
    data = pd.DataFrame(dict(policy=['preparation_h10'],status=['closed'],
        return_10=[.02],return_20=[.018],mark_return_10=[.02],buy_debit_10=[1e5],
        signal_date=pd.to_datetime(['2021-01-04']),holding_days=[11],
        ca_approx=[False],holding_anomaly=[False],unmodeled_action=[False]))
    path=tmp_path/'events.parquet';data.to_parquet(path,index=False)
    summarize([path],{'evaluation_signal_end':'2021-01-31'},tmp_path)
    table=pd.read_csv(tmp_path/'summary.csv')
    assert len(table)==12
    assert table.loc[table.policy.eq('wave_b2_h10'),'closed_trades'].iloc[0]==0
