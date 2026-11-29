from datetime import date,timedelta

import numpy as np
import pandas as pd


def test_all_registered_policies_remain_visible_and_same_cohort_baseline_paired():
    from core.strategy_three.exit_study import analyze
    from core.strategy_three.exit_rules import POLICIES
    rows=[]
    for policy in POLICIES:
        rows.append(dict(cohort='strict_plus_v2',policy=policy,ts_code='600000.SH',signal_date=date(2024,1,2),
            status='closed',return_10=.03 if policy=='flight60' else .01,return_20=.028 if policy=='flight60' else .008,
            mark_return_10=.03,mark_return_20=.028,ca_approx=False,holding_anomaly=False,unmodeled_action=False,
            holding_days=12,entry_quantity=1000))
    calendar=[date(2024,1,1)+timedelta(days=i) for i in range(100)]
    summary,annual,paired=analyze(pd.DataFrame(rows),calendar)
    assert len(summary)==22 and len(annual)==22*11
    flight=summary.loc[(summary.cohort=='strict_plus_v2')&(summary.policy=='flight60')].iloc[0]
    assert np.isclose(flight.delta_vs_h20,.02) and flight.paired_attempts==1
    assert not summary.candidate_pass.any()
    empty=summary.loc[(summary.cohort=='strict_four')&(summary.policy=='flight60')].iloc[0]
    assert empty.attempts==0 and empty.p_value==1
    assert len(paired)==11
