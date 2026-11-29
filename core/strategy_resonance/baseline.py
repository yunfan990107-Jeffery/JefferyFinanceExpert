"""Only the two frozen D23 replays, checked against all five archived tables."""
from dataclasses import replace
import json
from pathlib import Path
import time

import pandas as pd

from core.quant.research import strategy_one_final_validation as p
from core.quant.research.execution_budget import BudgetAuditEngine
from core.strategy_two.inputs import _write_json, sha256_file
from core.strategy_resonance.inputs import SOURCE, OUTPUT, load_prepared


def run(output=OUTPUT/'baseline-v1'):
    output = Path(output)
    if output.exists():
        raise FileExistsError('fresh baseline directory required')
    prepared = load_prepared()
    identity = sha256_file(SOURCE/'round2-label-free/replay_inputs/manifest.json')
    output.mkdir()
    result = dict(status='running', source_identity=identity, parity={}, production_changed=False)
    _write_json(output/'manifest.json', result)
    start = time.monotonic()
    for bp in (10, 20):
        folder = output/f'D23_slip{bp}'
        folder.mkdir()
        costs = replace(p.r.CostModel.load_defaults(), slippage_rate=bp/10000)
        provider, _ = p.original_provider(prepared, 'baseline', costs)
        engine = BudgetAuditEngine(prepared[1], 1e6, costs, valuation_field='close',
            corporate_actions=prepared[5], cancelled=set())
        p.r._reset_order_counter()
        print('baseline replay', bp, flush=True)
        p._save_result(folder, engine.run(provider), provider, engine, costs, identity)
        parity = {}
        for field in ('equity', 'fills', 'orders', 'trades', 'exposures'):
            actual = p.read_csv(folder/(field+'.csv'))
            expected = p.read_csv(SOURCE/f'round2-label-free/D23_slip{bp}'/(field+'.csv'))
            pd.testing.assert_frame_equal(actual, expected, check_dtype=False, check_exact=False, rtol=0, atol=1e-7)
            parity[field] = len(actual)
        result['parity'][str(bp)] = parity
        _write_json(output/'manifest.json', result)
        print('five-table parity', bp, parity, flush=True)
    result.update(status='complete', elapsed_seconds=time.monotonic()-start,
        artifacts={str(f.relative_to(output)): sha256_file(f) for f in output.rglob('*')
                   if f.is_file() and f.name != 'manifest.json'})
    _write_json(output/'manifest.json', result)
    print(json.dumps(result['parity']), flush=True)


if __name__ == '__main__':
    run()
