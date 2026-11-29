from importlib import import_module

import pandas as pd


def test_summarize_nullable_labels_conserves_each_candidate():
    from core.strategy_resonance.labels import HYPOTHESES
    frame = pd.DataFrame({'ts_code': ['A', 'B', 'C'],
        'trade_date': pd.to_datetime(['2020-01-02']*3).date, 'entry_hit': [True, True, False]})
    for h in HYPOTHESES:
        frame[h] = pd.Series([True, False, None], dtype='boolean')
    result = import_module('core.strategy_resonance.census').coverage(frame)
    assert len(result) == 15
    for _, part in result.groupby('hypothesis'):
        assert part.candidates.sum() == 3
        assert part.loc[part.state.eq('unknown'), 'candidates'].iloc[0] == 1


def test_b3_archive_cutoff_is_unknown_without_changing_parent():
    f = pd.DataFrame({'ts_code': ['A']*2, 'trade_date': pd.to_datetime(['2026-07-03', '2026-07-06']).date})
    old = f.iloc[:1].assign(b3_hit=True, b3_b2_date=pd.Timestamp('2026-06-30').date(), mode='b3')
    got = import_module('core.strategy_resonance.census').old_b3_states(f, old)
    assert bool(got.iloc[0].b3) and pd.isna(got.iloc[1].b3)
