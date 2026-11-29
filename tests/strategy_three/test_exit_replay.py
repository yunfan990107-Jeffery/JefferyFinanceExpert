import pandas as pd
import pytest

from core.quant.contracts import OrderSide
from core.strategy_two.events import StockReplay
from tests.strategy_two.test_execution import sample


def engine(frame,calendar=None,actions=None):
    from core.strategy_three.exit_rules import prepare_features
    from core.strategy_three.exit_replay import ExitReplay
    frame = frame.copy()
    frame['white_line'],frame['yellow_line'] = 9.,8.
    prepared = prepare_features(frame,frame.iloc[:0])
    return ExitReplay(prepared,list(frame.trade_date) if calendar is None else calendar,actions,entry_notional=10_000)


@pytest.mark.parametrize('case',['normal','blocked','partial','cash','stock','stock_partial'])
def test_fixed_baseline_preserves_original_full_fills_and_economics(case):
    bars = sample(40)
    actions = pd.DataFrame()
    if case == 'blocked':
        bars.loc[11,'down_limit'] = bars.loc[11,'open']
        bars.loc[12,'is_suspended'] = True
    if case in ('partial','stock_partial'):
        bars.loc[11:,'volume_shares'] = 2000
    if case in ('cash','stock','stock_partial'):
        actions = pd.DataFrame([dict(ts_code='600000.SH',record_date=bars.trade_date.iloc[2],ex_date=bars.trade_date.iloc[3],
            pay_date=bars.trade_date.iloc[15],div_listdate=bars.trade_date.iloc[13],cash_div=.2 if case=='cash' else 0,stk_div=.1 if case.startswith('stock') else 0)])
    new = engine(bars,actions=actions).event_policy(bars.trade_date.iloc[0],'fixed10',include_trace=True)
    old = StockReplay(bars,list(bars.trade_date),actions,entry_notional=10_000).event(bars.trade_date.iloc[0],horizon=10,include_trace=True)
    for key in ('status','entry_date','exit_date','entry_quantity','n_fills','remaining_shares'):
        assert new[key] == old[key],key
    for key in ('return_10','return_20','cash_dividends','buy_debit_10'):
        assert new[key] == pytest.approx(old[key]),key
    fields = ('side','trade_date','quantity','price','commission','stamp_duty','transfer_fee')
    assert [tuple(f[k] for k in fields) for f in new['fills']] == [tuple(f[k] for k in fields) for f in old['fills']]
    if case=='stock':
        assert new['ledger'][-1]['signal_date']==bars.trade_date.iloc[13]


def test_price_stop_observed_on_entry_close_cannot_sell_before_next_open():
    bars = sample(20)
    bars.loc[0,'continuous_low'] = 11.
    result = engine(bars).event_policy(bars.trade_date.iloc[0],'signal_low60',include_trace=True)
    assert result['fills'][0]['trade_date'] == bars.trade_date.iloc[1]
    assert result['fills'][-1]['trade_date'] == bars.trade_date.iloc[2]
    assert result['ledger'][-1]['signal_date'] == bars.trade_date.iloc[1]


def test_partial_profit_remains_pending_until_filled_then_risk_overrides():
    bars = sample(20)
    bars.loc[1:,'open'] = 12.2
    bars.loc[1:,'close'] = 12.2
    for col in ('continuous_open','continuous_close'):
        bars.loc[1:,col] = 12.2
    bars['up_limit'],bars['down_limit'] = 20.,5.
    # Entry reference is 10 but actual open 12.2, so 20% profit is 14.64+fees.
    bars.loc[2:4,'continuous_close'] = 15.
    bars.loc[3,'volume_shares'] = 1000  # at most 100 shares, 30% stage cannot finish
    bars.loc[4,'continuous_close'] = 8.  # next close full risk overrides unfilled remainder
    result = engine(bars).event_policy(bars.trade_date.iloc[0],'3221_60',include_trace=True)
    sells = [f for f in result['ledger'] if f['side']=='sell']
    assert len(sells)>=2 and sells[0]['quantity']==100
    assert result['remaining_shares']==0 and result['status']=='closed'
    assert sells[-1]['reason'] in ('signal_low','yellow_break')
    assert sum(f['quantity'] for f in sells) == result['entry_quantity']


def test_missing_next_calendar_quote_is_rejected_not_deferred_entry():
    bars = sample(10)
    calendar = list(bars.trade_date)
    result = engine(bars.drop(index=1),calendar).event_policy(calendar[0],'flight60')
    assert result['status']=='rejected' and result['reject_reason']=='data_quality'
