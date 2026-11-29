from datetime import date

import pandas as pd


def test_final_runner_authorises_only_four_existing_accounts_and_four_diagnostics():
    from core.quant.research.strategy_one_final_validation import REFERENCES, NEW_ACCOUNTS
    assert set(REFERENCES) == {'D23_slip10','D23_slip20','MA5_20_slip10','MA5_20_slip20'}
    assert set(NEW_ACCOUNTS) == {'match_ma_cross_slip10','match_ma_cross_slip20',
                                 'D23_miss_winner_slip10','MA5_20_miss_winner_slip10'}


def test_winner_omission_is_preidentified_from_closed_profit_not_future_provider():
    from core.quant.research.strategy_one_final_validation import winner_entry
    trades = pd.DataFrame([dict(ts_code='600000.SH', signal_date='2021-01-04', net_pnl=10.),
                           dict(ts_code='600001.SH', signal_date='2021-02-01', net_pnl=20.)])
    assert winner_entry(trades) == ('600001.SH', date(2021,2,1))
