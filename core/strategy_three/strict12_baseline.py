"""Identity guard and thin, semantics-explicit adapter for fixed B1-12 v1."""
import json
from pathlib import Path

from core.strategy_three.tail_inputs import style_matches
from core.strategy_two.inputs import ROOT, sha256_file


BASELINE = ROOT / 'docs/quant/strategies/strategy-03-b1/strict12-v1/baseline.json'


def verify_baseline(config=None, *, root=ROOT):
    path = BASELINE if config is None else Path(config)
    baseline = json.loads(path.read_text(encoding='utf-8'))
    if (baseline['baseline_id'] != 'strategy03.strict12.v1'
            or baseline['signal_field'] != 'strict12_proxy'
            or not baseline['entry_rules_frozen'] or baseline['production_enabled']
            or not baseline['risk_is_proxy']):
        raise ValueError('fixed baseline identity/semantics differ')
    for name, digest in baseline['identities'].items():
        if sha256_file(Path(root) / name) != digest:
            raise ValueError('fixed baseline drift: ' + name)
    return baseline


def match_baseline(universe, requests):
    for frame in (universe, requests):
        if any(str(c).startswith(('return_', 'mark_return_', 'future_', 'label_', 'outcome_')) for c in frame):
            raise ValueError('outcome label forbidden in baseline matching')
    if not requests.cohort.eq('strict12_proxy').all():
        raise ValueError('only the frozen twelve-condition cohort is permitted')
    # Alias only for reuse of the already audited generic matching mechanics:
    # there is no cash/value screen and no exclusion of every ordinary B1.
    view = universe.assign(cash_hit=universe.c12_risk, strict_four=universe.strict12_proxy)
    result = style_matches(view, requests)
    result['group'] = 'strict12_baseline'
    return result
