import pandas as pd

from core.strategy_trend.signals import scan_stock, industry_confirmation, FILTERS


def make_stock(values):
    days = pd.bdate_range('2021-01-04', periods=len(values))
    return pd.DataFrame(dict(ts_code='A', trade_date=days, continuous_close=values,
                             volume_shares=100., is_suspended=False, is_tradable=True,
                             is_st_approx=False, is_entry_eligible=True)), days


def test_break_is_strict_first_cross_and_excludes_signal_from_pivot():
    stock, days = make_stock([100.] * 61 + [102., 103., 101., 104.])
    stock.loc[61, 'volume_shares'] = 150.
    result = scan_stock(stock, days)
    assert result.signal_date.tolist() == [days[61], days[64]]
    assert result['pivot'].tolist() == [100., 103.]
    assert result.volume.tolist() == [True, False]
    assert result.near_pivot.tolist() == [True, True]


def test_previous_20_quotes_not_signal_volume_and_contraction_prefix():
    values = [98.] * 44 + [90,100] * 5 + [98,100] * 5 + [102,103]
    stock, days = make_stock(values)
    stock.loc[54:63,'volume_shares'] = 60.
    stock.loc[64,'volume_shares'] = 500.
    prefix = scan_stock(stock.iloc[:-1], days)
    full = scan_stock(stock, days)
    assert prefix.equals(full.loc[full.signal_date < days[-1]].reset_index(drop=True))
    assert full.contraction.tolist() == [True]


def test_suspension_and_ineligibility_never_enter():
    stock, days = make_stock([100.] * 61 + [150, 101, 99, 102])
    stock.loc[61,'is_suspended'] = True
    stock.loc[62,'is_st_approx'] = True
    assert scan_stock(stock, days).signal_date.tolist() == [days[64]]


def test_weekly_uses_only_completed_prior_weeks_and_leaves_unknown():
    stock, days = make_stock([100.] * 170 + [101,102])
    result = scan_stock(stock, days)
    assert result.weekly.tolist() == [True]
    assert result.week_source_day.iloc[0] < result.signal_date.iloc[0]
    short, short_days = make_stock([100.] * 61 + [101])
    assert pd.isna(scan_stock(short, short_days).weekly.iloc[0])


def test_pandas_bar_dates_and_python_calendar_align_to_same_unit():
    stock, days = make_stock([100.] * 170 + [101,102])
    stock.trade_date = stock.trade_date.astype('datetime64[ns]')
    assert scan_stock(stock, days.date).weekly.tolist() == [True]


def test_industry_missing_is_unknown_and_not_just_already_up():
    sector = pd.DataFrame(dict(ready120=[True,True,True,False],quoted_members=[20,20,20,20],
                               breadth20=[.48,.7,.45,.48],breadth_change5=[.12,.12,.12,.12],
                               return20=[.04,.02,.07,.01],return60=[.04,.04,.04,.04]))
    result = industry_confirmation(sector)
    assert result.iloc[:3].tolist() == [True,False,False]
    assert pd.isna(result.iloc[-1])
    assert len(FILTERS) == 5
