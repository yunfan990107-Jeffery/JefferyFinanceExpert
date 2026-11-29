"""Correction of every original D36 stage, reusing audited account replay."""
import json
from pathlib import Path
import pandas as pd
from core.quant.research import strategy_one_d37 as replay
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.corrected_staged_exit import CorrectedStagedExitRules
from core.quant.research.entry_aligned_review import review

OUTPUT = Path('research/backtests/2026-10-10-d39-legacy-tree-correction')
MODES = ['top3_baseline', 'aligned_early5', 'aligned_early8', 'aligned_extend', 'aligned_extend_trend', 'aligned_combined']


def run():
    previous = replay.OUTPUT, replay.MODES, replay.EntryAlignedExitRules
    try:
        replay.OUTPUT, replay.MODES, replay.EntryAlignedExitRules = OUTPUT, MODES, CorrectedStagedExitRules
        replay.run()
    finally:
        replay.OUTPUT, replay.MODES, replay.EntryAlignedExitRules = previous
    current = pd.read_csv(OUTPUT/'comparison.csv').set_index('candidate_id')
    d37 = pd.read_csv(replay.OUTPUT/'comparison.csv').set_index('candidate_id')
    fields = ['annualized_return', 'max_drawdown', 'sharpe', 'closed_event_count', 'event_win_rate', 'average_event_return']
    parity = {mode: {c: abs(current.loc[mode,c]-d37.loc[mode,c]) < 1e-8 for c in fields}
              for mode in ['aligned_early5','aligned_extend_trend']}
    if not all(all(v.values()) for v in parity.values()):
        raise ValueError('D37 corrected reference mismatch')
    r._write_json(OUTPUT/'correction_review.json', parity)
    review(OUTPUT, MODES)
    old = pd.read_csv(replay.D36/'comparison.csv').set_index('candidate_id')
    pd.DataFrame([dict(candidate_id=mode, old_cagr=old.loc[mode.removeprefix('aligned_'),'annualized_return'],
        aligned_cagr=current.loc[mode,'annualized_return']) for mode in MODES[1:]]).to_csv(OUTPUT/'alignment_correction.csv',index=False)
    manifest = json.loads((OUTPUT/'manifest.json').read_text(encoding='utf-8'))
    for name in ['strategy_one_d39.py','corrected_staged_exit.py','entry_aligned_review.py']:
        manifest['code_hashes'][name] = r._sha256(Path(__file__).with_name(name))
    manifest['input_hashes']['d37_comparison'] = r._sha256(replay.OUTPUT/'comparison.csv')
    manifest['output_hashes'] = {str(p.relative_to(OUTPUT)):r._sha256(p) for p in OUTPUT.rglob('*')
                                 if p.is_file() and p.name!='manifest.json'}
    r._write_json(OUTPUT/'manifest.json',manifest)


if __name__=='__main__':
    run()
