"""Pure registered peer summaries; accepts date indexes as well as timestamps."""
import json

import pandas as pd

from core.strategy_three.calendar_study import bootstrap
from core.strategy_three.strict12_confirm_peers import testing_family


def analyze_pairs(paired, calendar, previous, absolute):
    rows, annual, comparisons = [], [], []
    for (mode, bp), part in paired.groupby(['entry_mode', 'bp'], sort=True):
        matched = part.loc[part.matched]
        daily = matched.groupby('signal_date').increment.mean()
        stats = bootstrap(daily.reindex(calendar, fill_value=0.).to_numpy())
        comparisons.append(dict(comparison_id=f'{mode}_{bp}', entry_mode=mode, bp=int(bp), **stats))
        row = dict(entry_mode=mode, bp=int(bp), attempts=len(part), matched_attempts=len(matched),
            coverage=float(part.matched.mean()), matched_dates=len(daily), target_all=float(part.target_point.mean()),
            matched_target=float(matched.target_point.mean()), peer_mean=float(matched.peer_mean.mean()),
            increment=float(matched.increment.mean()), date_equal_increment=float(daily.mean()),
            unmatched_target=float(part.loc[~part.matched, 'target_point'].mean()),
            clean_pairs=int(matched.clean_pair.sum()), clean_increment=float(matched.loc[matched.clean_pair, 'increment'].mean()),
            open_targets=int(part.status.str.startswith('open').sum()),
            open_control_links=int(matched[[f'c{i}_peer_open' for i in range(3)]].sum().sum()),
            worst_increment=float(matched.worst_increment.mean()), positive_increment_years_2021_2025=0,
            worst_leave_one_year_daily=min(float(daily.loc[pd.to_datetime(daily.index).year != y].mean()) for y in range(2016, 2027)))
        for year in range(2016, 2027):
            g = part.loc[pd.to_datetime(part.signal_date).dt.year.eq(year)]
            sample = g.loc[g.matched]
            inc = float(sample.increment.mean()) if len(sample) else None
            annual.append(dict(entry_mode=mode, bp=int(bp), year=year, attempts=len(g), matched=len(sample),
                target=float(sample.target_point.mean()) if len(sample) else None,
                peers=float(sample.peer_mean.mean()) if len(sample) else None, increment=inc))
            row['positive_increment_years_2021_2025'] += int(2021 <= year <= 2025 and inc is not None and inc > 0)
        rows.append(row)
    family = testing_family(previous, comparisons)
    for row, c, adj in zip(rows, comparisons, family.global_holm46.iloc[42:]):
        c['global_holm46'] = float(adj)
        row.update(ci_low=c['low'], ci_high=c['high'], p_value=c['p_value'], global_holm46=float(adj))
        stress = next(r for r in rows if r['entry_mode'] == row['entry_mode'] and r['bp'] == 20)
        checks = dict(coverage=row['coverage'] >= .8, support=row['matched_attempts'] >= 500 and row['matched_dates'] >= 100,
            increment=row['ci_low'] > 0 and adj < .05 and row['increment'] > 0 and stress['increment'] > 0,
            years=row['positive_increment_years_2021_2025'] >= 4, leave=row['worst_leave_one_year_daily'] > 0,
            original_absolute=absolute[row['entry_mode']])
        row['gate_checks'] = json.dumps({k: bool(v) for k, v in checks.items()})
        row['candidate_pass'] = bool(all(checks.values()))
    return rows, annual, comparisons, family
