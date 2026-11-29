"""D46 post-run exposure diagnostics, never trading decisions or retrospective caps."""
from pathlib import Path
import json
import hashlib
import subprocess
import xml.etree.ElementTree as ET
import numpy as np
import pandas as pd
from core.quant.research.strategy_one_d46 import OUTPUT
from core.quant.research import strategy_one_d33_rank as r


def opening_exposures(samples, requests, fills, curve, quotes):
    frames = []
    for frame in [samples, requests, fills, curve, quotes]:
        frame = frame.copy()
        for name in ['trade_date', 'entry_date']:
            if name in frame:
                frame[name] = frame[name].map(str)
        frames.append(frame)
    samples, requests, fills, curve, quotes = frames
    additions = fills.loc[fills.reason.str.startswith('d46_add_')]
    if additions.empty:
        return pd.DataFrame()
    prices = quotes.set_index(['ts_code', 'trade_date'])
    state = samples.set_index(['ts_code', 'trade_date'])
    by_day = {day: part for day, part in samples.groupby('trade_date')}
    requested = requests.set_index('order_id')
    capital = curve.set_index('trade_date')
    rows = []
    for fill in additions.itertuples():
        day, code = fill.trade_date, fill.ts_code
        snapshot = state.loc[(code, day)]
        old = requested.loc[fill.order_id]
        change = 0.; available = True
        for position in by_day[day].itertuples():
            bar = prices.loc[(position.ts_code, day)]
            if not np.isfinite(bar.open) or bar.open <= 0:
                available = False
                break
            change += position.total_shares*(float(bar.open)-float(bar.close))
        # Undo all available same-day closing marks, keeping cash/receivables
        # fixed. Held symbols without a current quote retain their prior mark.
        # Invalid opening marks are unavailable, never filled with future close.
        nav = float(capital.loc[day, 'equity'])+change if available else np.nan
        raw_open = float(prices.loc[(code, day), 'open'])
        exposure = snapshot.total_shares*raw_open/nav if available and nav > 0 else np.nan
        ratio = snapshot.cumulative_buy_cost/(snapshot.signal_nav*.1)
        rows.append(dict(ts_code=code, entry_date=snapshot.entry_date, trade_date=day, order_id=fill.order_id,
            raw_open=raw_open, prior_signal_close=old.raw_close, open_gap=raw_open/old.raw_close-1,
            opening_nav=nav, opening_position_exposure=exposure, opening_marks_available=available,
            opening_above10pct=bool(exposure > .1+1e-9), positive_open_gap=bool(raw_open > old.raw_close),
            cumulative_buy_cost=snapshot.cumulative_buy_cost, initial10pct_budget=snapshot.signal_nav*.1,
            actual_buy_cost_to_plan=ratio, actual_buy_cost_above_plan=bool(ratio > 1+1e-9)))
    return pd.DataFrame(rows)


def run():
    cache = json.loads(Path('research/backtests/2026-10-15-d42-expanded-exits/feature_cache.json').read_text(encoding='utf-8'))
    if r._sha256(Path(cache['path'])) != cache['sha256']:
        raise ValueError('diagnostic quote cache drift')
    quotes = pd.read_parquet(cache['path'], columns=['ts_code', 'trade_date', 'open', 'close'])
    summary = pd.read_csv(OUTPUT/'comparison.csv'); overview = []; failed = []
    for name in summary.candidate_id:
        folder = OUTPUT/name
        fills = pd.read_csv(folder/'fills.csv'); requests = pd.read_csv(folder/'requests.csv')
        if requests.empty:
            continue
        samples = pd.read_parquet(folder/'samples.parquet')
        frame = opening_exposures(samples, requests, fills, pd.read_csv(folder/'equity.csv'), quotes)
        frame.to_csv(folder/'add_opening_exposures.csv', index=False)
        missing = requests.loc[~requests.order_id.isin(fills.order_id)].merge(
            pd.read_csv(folder/'orders.csv')[['order_id', 'target_date', 'persistent']], on='order_id', validate='one_to_one')
        failed.extend(dict(candidate_id=name, **item) for item in missing.to_dict('records'))
        overview.append(dict(candidate_id=name, actual_adds=len(frame), opening_marks_unavailable=int((~frame.opening_marks_available).sum()),
            opening_exposure_above10pct=int(frame.opening_above10pct.sum()),
            above10pct_with_positive_gap=int((frame.opening_above10pct & frame.positive_open_gap).sum()),
            actual_buy_cost_above_plan=int(frame.actual_buy_cost_above_plan.sum()),
            maximum_opening_exposure=frame.opening_position_exposure.max()))
    pd.DataFrame(overview).to_csv(OUTPUT/'opening_exposure_summary.csv', index=False)
    pd.DataFrame(failed).to_csv(OUTPUT/'unfilled_add_requests.csv', index=False)
    print(pd.DataFrame(overview).to_string(index=False))


def artifact_hashes(root):
    return {p.relative_to(root).as_posix(): r._sha256(p) for p in root.rglob('*') if p.is_file()
        and p != root/'manifest.json' and 'invalid-pre-exit-latch' not in p.relative_to(root).parts}


def archive():
    from core.quant.research.strategy_one_d44 import verify_completed
    registry = json.loads((OUTPUT/'trial_registry.json').read_text(encoding='utf-8'))
    reviewed = json.loads((OUTPUT/'independent_review.json').read_text(encoding='utf-8'))
    if reviewed['status'] != 'passed' or len(reviewed['accounts']) != 10:
        raise ValueError('independent review incomplete')
    if r._sha256(Path(__file__).with_name('budgeted_add_review.py')) != reviewed['review_code_sha256']:
        raise ValueError('review code changed since verified run')
    if r._sha256(OUTPUT/'SPEC.md') != registry['spec']:
        raise ValueError('SPEC changed since run')
    for name in registry['core_trials']:
        if not verify_completed(OUTPUT/name, registry['identity']):
            raise ValueError('missing account: '+name)
    for group in ['dependencies', 'source_hashes']:
        for name, digest in registry[group].items():
            if r._sha256(Path(name)) != digest:
                raise ValueError('input drift: '+name)
    for name, digest in registry['code'].items():
        if r._sha256(Path(__file__).with_name(name)) != digest:
            raise ValueError('execution source drift: '+name)
    regression = ET.parse(OUTPUT/'regression.xml').getroot()
    suites = list(regression.iter('testsuite'))
    counts = {field: sum(int(x.attrib.get(field, 0)) for x in suites) for field in ['tests', 'failures', 'errors', 'skipped']}
    if counts['tests'] < 618 or counts['failures'] or counts['errors'] or counts['skipped']:
        raise ValueError('full regression not proven')
    code = {str(p): r._sha256(p) for p in [Path(__file__), Path(__file__).with_name('budgeted_add.py'),
        Path(__file__).with_name('budgeted_add_review.py'), Path(__file__).with_name('strategy_one_d46.py'),
        Path('tests/quant/research/test_budgeted_add.py')]}
    disk = {**registry['dependencies'], **code}
    head = {}
    for name in disk:
        try:
            raw = subprocess.check_output(['git', 'show', 'HEAD:'+name.replace('\\', '/')], stderr=subprocess.DEVNULL)
            head[name] = hashlib.sha256(raw).hexdigest()
        except subprocess.CalledProcessError:
            head[name] = None
    invalid = OUTPUT/'invalid-pre-exit-latch'
    manifest = dict(status='complete', identity=registry['identity'], formal_strategy='unchanged D23',
        policy_decision='all four confirmation add candidates rejected by preregistered gates',
        output_hashes=artifact_hashes(OUTPUT), code_hashes=code, dependency_disk_hashes=registry['dependencies'],
        dependency_git_head_hashes=head, source_hashes=registry['source_hashes'],
        quote_cache_sha256=reviewed['quote_cache_sha256'], regression=counts,
        invalid_debug_hashes={p.relative_to(OUTPUT).as_posix(): r._sha256(p) for p in invalid.rglob('*') if p.is_file()},
        invalid_debug_status='engineering drafts only; excluded from verified performance',
        limitations=['all historical data already observed', 'planned 10% budget is not next-open hard cap',
            'budget audit uses saved free cash; economic cash and shares independently reconstructed',
            'subsequent exits and portfolio allocation can change after additions'])
    r._write_json(OUTPUT/'manifest.json', manifest)
    print('[D46] archived', len(manifest['output_hashes']), 'verified artifacts;', counts, flush=True)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(); parser.add_argument('--archive', action='store_true')
    args = parser.parse_args()
    archive() if args.archive else run()
