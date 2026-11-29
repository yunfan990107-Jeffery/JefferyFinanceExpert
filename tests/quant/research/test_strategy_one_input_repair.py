from datetime import date

import pandas as pd


def test_input_repair_never_uses_outcome_or_period_to_build_eligible_panel():
    from core.quant.research.strategy_one_input_repair import cash_events
    hits=pd.DataFrame([dict(ts_code='600000.SH',trade_date=date(2020,12,31),raw_hit=True,
                            technical_score=80.,factor_score=float('nan'),cash_hit=False,
                            strict_excess=999.,period='purged')])
    events=cash_events(hits)
    assert events.columns.tolist()==['signal_id','ts_code','signal_date','slot_return','period']
    assert events.slot_return.tolist()==[0.]
    assert events.period.tolist()==['input_only']
    assert events.signal_date.tolist()==[pd.Timestamp('2020-12-31')]


def test_repair_replaces_only_cash_columns_without_changing_raw_technical_signal():
    from core.quant.research.strategy_one_input_repair import replace_cash
    original=pd.DataFrame([dict(ts_code='600000.SH',trade_date=date(2020,12,31),raw_hit=True,
                               technical_score=80.,factor_score=float('nan'),cash_hit=False)])
    scored=pd.DataFrame([dict(ts_code='600000.SH',signal_date=pd.Timestamp('2020-12-31'),factor_score=.9,factor_hit=True)])
    fixed=replace_cash(original,scored)
    assert fixed.raw_hit.tolist()==[True]
    assert fixed.technical_score.tolist()==[80.]
    assert fixed.cash_hit.tolist()==[True]
    assert fixed.factor_score.tolist()==[.9]
