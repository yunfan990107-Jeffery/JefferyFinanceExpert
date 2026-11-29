import copy
import json
from pathlib import Path

import pytest


def registry(tmp_path):
    from core.strategy_platform.registry import StrategyRegistry
    return StrategyRegistry(tmp_path)


def test_catalog_separates_frozen_strategy_and_template(tmp_path):
    rows = registry(tmp_path).list()
    assert {x['id'] for x in rows} >= {'strategy-one-d23', 'strategy-one-ma', 'double-five-template'}
    frozen = next(x for x in rows if x['id'] == 'strategy-one-d23')
    assert frozen['status'] == 'frozen_research'
    assert frozen['capabilities'] == ['screen', 'backtest', 'compare']
    assert len(frozen['definition_hash']) == 64
    assert frozen['modules']['ranking']


def test_fork_is_content_addressed_and_does_not_overwrite_template(tmp_path):
    store = registry(tmp_path)
    original = store.get('double-five-template')
    spec = copy.deepcopy(original['spec'])
    spec['portfolio']['target_weight'] = 0.05
    child = store.create_experiment('double-five-template', '较轻仓实验', spec)
    assert child['id'].startswith('experiment-')
    assert child['status'] == 'experiment'
    assert store.get('double-five-template') == original
    assert store.get(child['id'])['spec']['portfolio']['target_weight'] == 0.05
    assert store.create_experiment('double-five-template', '较轻仓实验', spec) == child


@pytest.mark.parametrize('change', ['exit', 'portfolio', 'fill', 'factor', 'leverage', 'param'])
def test_rejects_unsafe_or_incomplete_experiments(tmp_path, change):
    store = registry(tmp_path)
    spec = copy.deepcopy(store.get('double-five-template')['spec'])
    if change == 'exit':
        spec.pop('exit_profile', None)
    elif change == 'portfolio':
        spec.pop('portfolio')
    elif change == 'fill':
        spec['execution']['fill_at'] = 'same_close'
    elif change == 'factor':
        spec['factors'][0]['name'] = 'untrusted.python'
    elif change == 'param':
        spec['factors'][0]['params']['unknown_parameter'] = 1
    else:
        spec['portfolio']['target_weight'] = 0.9
    with pytest.raises(ValueError):
        store.create_experiment('double-five-template', 'invalid', spec)


def test_frozen_strategy_cannot_be_forked_as_declarative_spec(tmp_path):
    with pytest.raises(ValueError, match='冻结'):
        registry(tmp_path).create_experiment('strategy-one-d23', 'invalid', {})


def test_registry_rejects_path_ids_and_tampered_experiment(tmp_path):
    store = registry(tmp_path)
    with pytest.raises(KeyError):
        store.get('../.env')
    child = store.create_experiment('double-five-template', 'test', store.get('double-five-template')['spec'])
    path = tmp_path / 'definitions' / f"{child['id']}.json"
    payload = json.loads(path.read_text(encoding='utf-8'))
    payload['spec']['portfolio']['target_weight'] = 0.05
    path.write_text(json.dumps(payload), encoding='utf-8')
    with pytest.raises(ValueError, match='identity'):
        store.get(child['id'])
