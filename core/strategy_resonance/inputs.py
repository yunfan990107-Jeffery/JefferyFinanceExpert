"""Verify immutable file inputs; no database or outcome-derived signal universe."""
import importlib.util
import json
from pathlib import Path

from core.strategy_three.calendar_study import checked_parts
from core.strategy_three.strict12_baseline import verify_baseline
from core.strategy_two.double5_complement import verify_dependency_hashes
from core.strategy_two.inputs import ROOT, sha256_file

SOURCE = ROOT / 'research/backtests/2026-10-19-d56-final-validation'
SNAPSHOT = SOURCE / 'round2-label-free/replay_inputs'
BRICK = ROOT / 'data/strategy_two/2026-10-22-brick-v1'
THREE = ROOT / 'research/backtests/2026-10-25-strategy-three-b1'
BUNDLE = ROOT / 'data/strategy_three/2026-10-25-b1-v1'
OUTPUT = ROOT / 'research/backtests/2026-11-02-strategy-one-resonance'


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def load_prepared():
    spec = importlib.util.spec_from_file_location('resonance_frozen_reproduce', SOURCE/'reproduce.py')
    loader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loader)
    return loader.load()


def freeze():
    ids = {}
    fixed = verify_baseline()
    parent_root = ROOT / fixed['reference_run']
    parent, signals = checked_parts(parent_root, 'input_parts', ids)
    _, warmups = checked_parts(parent_root, 'warmup_parts', ids)
    source, quotes = checked_parts(BUNDLE, 'parts', ids)
    brick, bricks = checked_parts(BRICK, 'parts', ids)
    verify_dependency_hashes(brick['code_hashes'])
    _, contexts = checked_parts(THREE/'entry-quality-v2', 'context_parts', ids)
    old, old_parts = checked_parts(THREE/'b23-census-v2', 'occurrence_parts', ids)
    _, image_parts = checked_parts(THREE/'b2-image-inputs-v1', 'occurrence_parts', ids)
    assert all(len(p) == 55 for p in (signals, warmups, quotes, bricks, old_parts, image_parts))
    snapshot = read_json(SNAPSHOT/'manifest.json')
    for name, digest in snapshot['hashes'].items():
        path = SNAPSHOT / name
        if sha256_file(path) != digest:
            raise ValueError('D56 snapshot drift: '+name)
        ids[str(path)] = digest
    for path in (SNAPSHOT/'manifest.json', SOURCE/'reproduce.py',
                 OUTPUT/'PROTOCOL.md', ROOT/'docs/quant/strategies/strategy-01-double5-cash-value-breadth/resonance-research-plan-2026-11-02.md',
                 ROOT/'core/strategy_three/b2_image.py', ROOT/'core/strategy_three/perfect_signals.py',
                 ROOT/'core/quant/factors/common.py', ROOT/'core/quant/factors/zg_brick.py'):
        ids[str(path)] = sha256_file(path)
    for name, digest in {**source['dependencies']['current_hashes'], **source['code_hashes']}.items():
        path = ROOT / name
        if sha256_file(path) != digest:
            raise ValueError('frozen formula/runtime drift: '+name)
        ids[str(path)] = digest
    for path in Path(__file__).parent.glob('*.py'):
        ids[str(path)] = sha256_file(path)
    return dict(source_identities=ids, calendar=parent['calendar'], quote_parts=quotes,
        signal_parts=signals, warmup_parts=warmups, brick_parts=bricks,
        context_parts=contexts, old_b3_parts=old_parts, image_parts=image_parts)


def verify_ids(identities):
    for path, digest in identities.items():
        if sha256_file(path) != digest:
            raise ValueError('input/code changed: '+path)
