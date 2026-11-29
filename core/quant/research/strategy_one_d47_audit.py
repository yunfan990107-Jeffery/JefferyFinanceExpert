"""D47 evidence authorization and retrospective continuation audit, not new alpha."""
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import hashlib
import json
import subprocess
import os
import duckdb
import xml.etree.ElementTree as ET
import numpy as np
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.strategy_one_d19 import apply_market_variant, _prepare_candidates
from core.quant.research.strategy_one_d23 import _candidate_strategy_payload
from core.quant.research.strategy_one_d31 import FROZEN
from core.quant.research.matrix import ENGINE_BAR_COLUMNS
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.research.startup_risk_policy import RiskPolicyEngine
from core.quant.research.budgeted_add_review import validate_ledger
from core.quant.research.strategy_one_forward import assert_candidate_overlap_parity
from core.quant.data.repository import QuantRepository

OUTPUT = Path('research/backtests/2026-10-17-d47-exit-authorization')
FOLDERS = ['2026-10-10-d40-executable-exit-paths', '2026-10-11-d41-conditional-continuation',
    '2026-10-15-d42-expanded-exits', '2026-10-15-d43-startup-attribution',
    '2026-10-17-d44-startup-risk-policy', '2026-10-17-d45-signal-reliability', '2026-10-17-d46-budgeted-add']
MA60_LOW, MA60_MID, ADVANCER = .3113486779233738, .45240184963500213, .7256424184445597
AS_OF = date(2026, 10, 17)
FORWARD = Path('data/quant/research_cache/strategy-one-forward/20260828-20260929')
OLD_SHADOW = Path('research/backtests/2026-09-30-strategy-one-forward-shadow')


def sha256(path):
    with Path(path).open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def verify_manifest(folder, cache=None):
    folder = Path(folder); saved = read_json(folder/'manifest.json'); counts = {}
    cache = {} if cache is None else cache
    groups = ['output_hashes', 'input_hashes', 'source_hashes', 'code_hashes', 'execution_code_hashes', 'dependency_disk_hashes']
    if not saved.get('output_hashes'):
        raise ValueError('missing output hashes')
    for group in groups:
        for name, expected in saved.get(group, {}).items():
            path = folder/name if group == 'output_hashes' else Path(name)
            if group == 'code_hashes' and path.parent == Path('.'):
                path = Path('core/quant/research')/path
            resolved = path.resolve()
            # Archived paths are data, never commands. Research dependencies must
            # stay within the user's repository, including absolute old records.
            if not (resolved.is_relative_to(Path.cwd().resolve()) or
                    (group == 'output_hashes' and resolved.is_relative_to(folder.resolve()))):
                raise ValueError('source outside workspace: '+str(path))
            stat = resolved.stat(); key = (str(resolved), stat.st_size, stat.st_mtime_ns)
            if key not in cache:
                cache[key] = sha256(resolved)
            if cache[key] != expected:
                raise ValueError('source/output drift: '+str(path))
            counts[group] = counts.get(group, 0)+1
    if saved.get('defaults_sha256') and sha256('config/quant/defaults.json') != saved['defaults_sha256']:
        raise ValueError('defaults drift')
    return dict(manifest_sha256=sha256(folder/'manifest.json'), recorded_status=saved.get('status', 'legacy_verified_archive'),
        **counts)


def independent_market_gate(market):
    market = market.sort_values('trade_date').copy()
    if market.trade_date.duplicated().any():
        raise ValueError('duplicate market date')
    market['above_ma20_ratio_lag5'] = market.above_ma20_ratio.shift(5)
    market['d17_market_day'] = market.above_ma60_ratio.le(MA60_LOW) & market.above_ma20_ratio.gt(market.above_ma20_ratio_lag5)
    strong = market.advancer_ratio.ge(ADVANCER) & market.above_ma60_ratio.le(MA60_MID)
    market['entry_market_day'] = market.d17_market_day | strong
    market['strong_only_day'] = strong & ~market.d17_market_day
    return market


def verify_forward_inputs(folder, frozen_manifest, mainboard_codes):
    folder = Path(folder); original = read_json(frozen_manifest); audit = read_json(folder/'audit.json')
    path = Path(original['inputs']['candidate_cache'])
    if sha256(frozen_manifest) != audit['frozen_manifest_sha256']:
        raise ValueError('forward source manifest drift')
    digest = sha256(path)
    if digest != original['inputs']['candidate_cache_sha256'] or digest != audit['frozen_candidate_sha256']:
        raise ValueError('forward original candidate drift')
    frozen = pd.read_parquet(folder/'overlap-frozen.parquet')
    fresh = pd.read_parquet(folder/'overlap-fresh.parquet')
    count = assert_candidate_overlap_parity(frozen, fresh)
    con = duckdb.connect()
    try:
        raw = con.execute('SELECT * FROM read_parquet(?) WHERE trade_date BETWEEN ? AND ?',
            [Path(os.path.relpath(path, Path.cwd())).as_posix(), frozen.trade_date.min(), frozen.trade_date.max()]).df()
    finally:
        con.close()
    raw = raw.loc[raw.ts_code.isin(mainboard_codes)]
    assert_candidate_overlap_parity(raw, frozen)
    if count != audit['overlap_parity_rows']:
        raise ValueError('overlap row count')
    return dict(status='passed', overlap_rows=count, original_candidate_sha256=digest,
        source_hashes={str(p):sha256(p) for p in [Path(frozen_manifest), path, folder/'audit.json',
            folder/'overlap-frozen.parquet', folder/'overlap-fresh.parquet', folder/'candidates.parquet'] if p.exists()})


def continuation_summary(fills, *, cutoff, cutoff_equity, ending_equity, inherited_positions, ending_positions):
    future = fills.loc[pd.to_datetime(fills.trade_date).gt(pd.Timestamp(cutoff))]
    buys = int(future.side.eq('buy').sum()); sells = int(future.side.eq('sell').sum())
    return dict(mode='retrospective_continuation_replay', cutoff=str(cutoff), inherited_positions=inherited_positions,
        new_buy_fills=buys, sell_fills=sells, ending_positions=ending_positions,
        flat_entire_period=bool(inherited_positions == 0 and buys == 0),
        cutoff_equity=cutoff_equity, ending_equity=ending_equity, period_return=ending_equity/cutoff_equity-1,
        genuine_prospective_performance=False, new_entry_win_rate=None)


def followup_config(as_of, latest_data, calendar_end, future_sessions):
    if any(d <= as_of for d in future_sessions):
        raise ValueError('new followup sessions must be after freeze date')
    ready = latest_data >= as_of-timedelta(days=3) and calendar_end > as_of and bool(future_sessions)
    return dict(frozen_as_of=str(as_of), state='data_calendar_ready' if ready else 'waiting_for_fresh_data_and_calendar',
        formal_strategy='D23/v3', challengers=[], first_future_session=str(min(future_sessions)) if future_sessions else None,
        ready_for_live_signals=bool(ready), readiness_scope='data and calendar prerequisites only, not automatic execution',
        latest_local_data=str(latest_data), calendar_through=str(calendar_end), predictions_created=0,
        automatic_execution_enabled=False, automatic_ingestion_enabled=False,
        no_backfill=True, append_only_required=True, minimum_signal_date_exclusive=str(as_of),
        incomplete_data_action='do not emit a buy or a false no-signal snapshot',
        market_closed_gate_action='record no new entry; still process inherited positions',
        missing_model_action='not applicable: formal D23 has no learned forecast model')


def run_continuation(prepared, bars, actions, cutoff, output, reference):
    output = Path(output); output.mkdir(parents=True, exist_ok=True)
    spec, _, ranked, _, strong, _, _, _, _ = prepared
    frame = ranked.loc[ranked.entry_hit, ['ts_code', 'trade_date', 'entry_hit', 'rank_score']].rename(
        columns={'entry_hit':r.HIT_COLUMN, 'rank_score':r.SCORE_COLUMN})
    costs = r.CostModel.load_defaults()
    rules = r._StrategyOneExitRules(spec, frame, bars, params=r.FIXED_EXIT_PARAMS)
    raw = r._SignalExecutor(spec, frame, rules, costs)
    capped = r.RecentCohortPositionCap(r.RegimePositionCap(raw, strong), rule='any_loss')
    snapshots = []; boundary = {}; ending = {}
    dates = {}
    def provider(day, portfolio, market):
        orders = capped(day, portfolio, market)
        if day >= cutoff:
            held = {c:p for c,p in portfolio.positions.items() if p.total_shares > 0}
            for code, p in held.items():
                if code not in dates:
                    dates[code] = np.array(bars.loc[bars.ts_code.eq(code), 'trade_date'].sort_values(), dtype='datetime64[D]')
                age = int(np.searchsorted(dates[code], np.datetime64(day), side='right')-
                    np.searchsorted(dates[code], np.datetime64(p.last_buy_date)))
                bar = market.bar(day, code)
                snapshots.append(dict(trade_date=day, ts_code=code, entry_date=p.last_buy_date, age=age,
                    shares=p.shares, pending_shares=p.pending_shares, total_shares=p.total_shares,
                    average_cost=p.average_cost, cost_amount=p.cost_amount,
                    raw_close=float(bar.close) if bar is not None else None,
                    original_exit_requested=any(o.ts_code == code and o.side == r.OrderSide.SELL for o in orders)))
            if day == cutoff:
                boundary.update(positions={c:dict(shares=p.shares, pending_shares=p.pending_shares,
                    cost_amount=p.cost_amount, entry_date=str(p.last_buy_date)) for c,p in held.items()},
                    pending_full_exit_codes=[o.ts_code for o in orders if o.side == r.OrderSide.SELL])
            ending['positions'] = len(held)
        return orders
    engine = RiskPolicyEngine(bars, 1e6, costs, corporate_actions=actions, cancelled=set())
    r._reset_order_counter(); result = engine.run(provider)
    prefix = result.equity_curve.loc[result.equity_curve.trade_date.le(cutoff)].astype({'trade_date':str})
    pd.testing.assert_frame_equal(prefix.reset_index(drop=True), pd.read_csv(Path(reference)/'equity.csv'),
        check_dtype=False, rtol=0, atol=1e-7)
    fills = pd.DataFrame([asdict(f) for f in result.fills])
    saved = fills.loc[fills.trade_date.le(cutoff)].astype({'trade_date':str, 'side':str}).reset_index(drop=True)
    pd.testing.assert_frame_equal(saved, pd.read_csv(Path(reference)/'fills.csv'), check_dtype=False, rtol=0, atol=1e-7)
    trades = r.add_signal_dates(r.closed_episode_rows(result.fills, result.corporate_actions), result.orders, result.fills)
    corp = pd.DataFrame([asdict(x) for x in result.corporate_actions], columns=['ts_code','effective_date','cash_amount','stock_shares'])
    independent = validate_ledger(fills, corp, pd.DataFrame(), result.equity_curve, bars, costs, trades=pd.DataFrame(trades))
    for filename, table in [('equity', result.equity_curve), ('fills', fills), ('orders', pd.DataFrame([asdict(o) for o in result.orders])),
            ('corporate_actions', corp), ('trades', pd.DataFrame(trades)), ('forward_states', pd.DataFrame(snapshots))]:
        table.to_csv(output/(filename+'.csv'), index=False)
    cutoff_equity = float(prefix.equity.iloc[-1]); ending_equity = float(result.equity_curve.equity.iloc[-1])
    summary = continuation_summary(fills, cutoff=cutoff, cutoff_equity=cutoff_equity, ending_equity=ending_equity,
        inherited_positions=len(boundary['positions']), ending_positions=ending['positions'])
    order_dates = {o.order_id:o.signal_date for o in result.orders}
    audit = dict(status='passed', exact_prefix_equity_dates=len(prefix), exact_prefix_fills=len(saved),
        next_open=all(f.trade_date > order_dates[r.original_order_id(f.order_id)] for f in result.fills),
        min_cash=float(result.equity_curve.cash.min()), cost_repairs=engine.cost_repairs, independent=independent)
    if not audit['next_open'] or audit['min_cash'] < -1e-7:
        raise ValueError('continuous execution audit')
    r._write_json(output/'boundary.json', boundary); r._write_json(output/'independent_review.json', audit)
    r._write_json(output/'summary.json', summary)
    return summary


def exit_authorization():
    roots = [Path('research/backtests')/name for name in FOLDERS]
    evidence = {}
    for root, name in [(roots[0],'independent_review.json'), (roots[1],'independent_review.json'),
            (roots[2],'independent_prediction_review.json'), (roots[3],'independent_review.json'),
            (roots[4],'independent_review.json'), (roots[5],'independent_review.json'), (roots[6],'independent_review.json')]:
        check = read_json(root/name)
        if check['status'] != 'passed':
            raise ValueError('unverified semantic evidence')
        evidence[root.name] = dict(review_file=str(root/name), status=check['status'], sha256=sha256(root/name))
    gate_sources = [(roots[2],'prediction_gates.json','passed'), (roots[3],'prediction_gates.json','passed'),
        (roots[4],'observation_gates.json','observation_candidate'), (roots[5],'screen_gates.json','authorized_account'),
        (roots[6],'observation_gates.json','observation_candidate')]
    rows = []
    for root, name, flag in gate_sources:
        gates = read_json(root/name)
        # D45 saves the same decision under "authorized"; resolve explicitly,
        # never treat a missing decision as false evidence.
        if root == roots[5]:
            flag = 'authorized' if gates and 'authorized' in next(iter(gates.values())) else flag
        for candidate, item in gates.items():
            if flag not in item:
                raise ValueError('missing source gate decision: '+str(root)+' '+candidate)
            rows.append(dict(source=root.name, candidate=candidate, passed=bool(item[flag]),
                failed_checks=[k for k,v in item.get('checks',{}).items() if not v]))
    if any(x['passed'] for x in rows):
        raise ValueError('new evidence requires explicit policy preregistration; cannot auto skip D47')
    return dict(status='no_new_exit_policy_authorized', new_exit_trials=[], source_gates=rows, semantic_review_sources=evidence,
        startup_policy='D44 aligned 20-day risk trims failed account gates',
        mature_policy='D42 ages 10/20 predictors failed; do not apply startup model to mature holdings',
        new_add_state='D46 confirmation failed; cost-stop case is explanatory, not evidence for a new stop model',
        limitation='not proof that fixed20 is optimal or that every dynamic exit is ineffective')


def run():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    if (OUTPUT/'manifest.json').exists():
        verified = verify_manifest(OUTPUT)
        print('[D47] existing final archive verified; use a new output directory for new data', verified, flush=True)
        return
    identity_files = [Path(__file__), OUTPUT/'SPEC.md', FROZEN, FORWARD/'audit.json', FORWARD/'candidates.parquet',
        Path('core/quant/research/strategy_one_forward.py'), Path('core/quant/research/budgeted_add_review.py'),
        Path('research/backtests/2026-10-17-d46-budgeted-add/manifest.json')]
    identity_data = {str(p):sha256(p) for p in identity_files}
    identity = hashlib.sha256(json.dumps(identity_data, sort_keys=True).encode()).hexdigest()
    r._write_json(OUTPUT/'run_identity.json', dict(identity=identity, input_and_code_hashes=identity_data))
    cache = {}; proofs = {}
    for name in FOLDERS:
        proofs[name] = verify_manifest(Path('research/backtests')/name, cache)
        print('[D47] source archive verified', name, flush=True)
    r._write_json(OUTPUT/'source_integrity.json', dict(status='passed', studies=proofs, unique_files=len(cache)))
    authorization = exit_authorization()
    r._write_json(OUTPUT/'exit_authorization.json', authorization)
    settings = r.QuantSettings.from_env(); repo = QuantRepository(settings.db_path, read_only=True)
    forward_audit = read_json(FORWARD/'audit.json'); old_summary = read_json(OLD_SHADOW/'summary.json')
    cutoff = date(2026,8,27); start = date(2026,8,28)
    try:
        first, latest, raw_rows = repo.connection.execute('SELECT min(trade_date),max(trade_date),count(*) FROM raw_daily').fetchone()
        calendar_end = repo.connection.execute('SELECT max(cal_date) FROM trade_calendar').fetchone()[0]
        if str(latest) != forward_audit['end'] or repo.data_version() != forward_audit['data_version']:
            raise ValueError('new data requires regenerated candidate audit; do not skip unreviewed sessions')
        dates = repo.load_trade_dates(start, latest)
        future = repo.load_trade_dates(AS_OF+timedelta(days=1), AS_OF+timedelta(days=30))
        overlap = verify_forward_inputs(FORWARD, Path('research/backtests/2026-09-22-d23-recent-cohort-risk/manifest.json'),
            repo.mainboard_security_codes())
        r._write_json(OUTPUT/'overlap_review.json', overlap)
        market = repo.load_market_states(date(2026,7,1), latest, 'market.v1')[
            ['trade_date','above_ma20_ratio','above_ma60_ratio','advancer_ratio']]
        daily = independent_market_gate(market)
        daily = daily.loc[daily.trade_date.between(start, latest)].copy()
        if list(daily.trade_date) != dates:
            raise ValueError('market/calendar missing sessions')
    finally:
        repo.close()
    candidates = pd.read_parquet(FORWARD/'candidates.parquet')
    candidates.trade_date = pd.to_datetime(candidates.trade_date).dt.date
    part = candidates.loc[candidates.trade_date.between(start, latest)].copy()
    metrics = ['above_ma20_ratio','above_ma20_ratio_lag5','above_ma60_ratio']
    for name in metrics:
        observed = part.groupby('trade_date')[name]
        if observed.nunique().gt(1).any():
            raise ValueError('stock-dependent market value')
        actual = observed.first().reindex(dates)
        expected = daily.set_index('trade_date')[name].reindex(dates)
        if not np.allclose(actual, expected, equal_nan=True, rtol=0, atol=1e-12):
            raise ValueError('cached market lag drift: '+name)
    gate = apply_market_variant(_prepare_candidates(part, market), 'union_low_mid_5slot')
    direct = daily.set_index('trade_date').entry_market_day
    raw = part.raw_hit.fillna(False).astype(bool); cash = part.cash_hit.fillna(False).astype(bool)
    independent_hit = raw & cash & part.trade_date.map(direct)
    if not np.array_equal(gate.entry_hit.to_numpy(), independent_hit.to_numpy()):
        raise ValueError('forward gate mismatch')
    fresh_summary = dict(start=str(start), end=str(latest), data_version=forward_audit['data_version'],
        raw_signal_rows=int(raw.sum()), cash_signal_rows=int((raw&cash).sum()),
        formal_market_gated_rows=int(gate.entry_hit.sum()), formal_market_gated_days=int(gate.loc[gate.entry_hit,'trade_date'].nunique()))
    for name, value in fresh_summary.items():
        if old_summary[name] != value:
            raise ValueError('old shadow summary mismatch: '+name)
    if fresh_summary['formal_market_gated_rows']:
        raise ValueError('new entries require extended ranking; audit cannot assume zero')
    daily.to_csv(OUTPUT/'market_gate_daily.csv', index=False)
    gate.loc[gate.entry_hit].to_csv(OUTPUT/'formal_candidates_rechecked.csv', index=False)
    r._write_json(OUTPUT/'candidate_recheck.json', dict(**fresh_summary, sessions=len(dates),
        latest_local_raw_rows=raw_rows, earliest_local_daily=str(first), current_as_of=str(AS_OF),
        historical_replay_not_new_prediction=True, days_since_latest_local_data=(AS_OF-latest).days,
        source_hashes={str(p):sha256(p) for p in [FORWARD/'audit.json', FORWARD/'candidates.parquet', OLD_SHADOW/'summary.json']}))
    config = followup_config(AS_OF, latest, calendar_end, future)
    previous = read_json(OUTPUT/'frozen_followup.json') if (OUTPUT/'frozen_followup.json').exists() else None
    if previous and previous['frozen_as_of'] != str(AS_OF):
        raise ValueError('existing followup epoch mismatch')
    config['frozen_at'] = previous['frozen_at'] if previous else datetime.now(timezone(timedelta(hours=8))).isoformat()
    config['production_code_hashes'] = read_json('research/backtests/2026-09-22-d23-recent-cohort-risk/manifest.json')['inputs']['runtime_code_files']
    for name, digest in config['production_code_hashes'].items():
        if sha256(Path('core/quant')/name) != digest:
            raise ValueError('formal runtime drift')
    r._write_json(OUTPUT/'frozen_followup.json', config)
    prepared = r._prepare(settings)
    if prepared[-1]['database_version'] != forward_audit['data_version']:
        raise ValueError('database changed during audit')
    repo = QuantRepository(settings.db_path, read_only=True)
    try:
        extra = repo.load_standard_bars(start, latest, sorted(prepared[1].ts_code.unique()))
        actions = CorporateActionBook(repo.load_corporate_actions(date(2016,1,4), latest))
    finally:
        repo.close()
    bars = pd.concat([prepared[1][ENGINE_BAR_COLUMNS], extra[ENGINE_BAR_COLUMNS]], ignore_index=True)
    config['full_strategy_payload'] = _candidate_strategy_payload(prepared[0], 'recent_cohort_any_loss_cap5')
    config['input_candidate_cache_sha256'] = prepared[-1]['candidate_cache_sha256']
    config['historical_cutoff'] = str(cutoff)
    r._write_json(OUTPUT/'frozen_followup.json', config)
    continuation = run_continuation(prepared, bars, actions, cutoff, OUTPUT/'continuous_d23',
        Path('research/backtests/2026-10-17-d46-budgeted-add/d23_full10'))
    git_evidence = {}
    for name in ['research/backtests/2026-09-22-d23-recent-cohort-risk/manifest.json', str(OLD_SHADOW/'summary.json')]:
        git_evidence[name] = subprocess.check_output(['git','log','--diff-filter=A','--format=%h %aI %cI','--',name],text=True).strip()
    r._write_json(OUTPUT/'followup_review.json', dict(status='checked_not_prospectively_validated',
        prior_record_role='candidate-only retrospective summary', creation_commit_evidence=git_evidence,
        historical_rule_freeze_before_all_shadow_dates_proven=False, daily_predecision_snapshots_proven=False,
        retrospective_continuation=continuation, future_setup=config['state'],
        current_live_predictions_created=0, no_front_win_rate_or_annualized_claim=True))
    r._write_json(OUTPUT/'run_status.json', dict(status='evidence_and_continuation_complete',
        identity=identity,
        source_studies=len(proofs), unique_source_files=len(cache), exit_trials_authorized=0,
        forward_recheck_sessions=len(dates), formal_strategy='unchanged D23'))
    print('[D47]', continuation, flush=True)


def seal_archive(output=OUTPUT):
    """Require scoped evidence, immutable inputs and fresh full-test XML before seal."""
    output = Path(output)
    if not (output/'acceptance-audit.json').exists():
        raise ValueError('scope audit required before final archive')
    acceptance = read_json(output/'acceptance-audit.json')
    required = {f'R{i:02}' for i in range(1,21)}
    if set(acceptance['requirements']) != required:
        raise ValueError('scope audit is missing a requirement')
    for item in acceptance['requirements'].values():
        if item['status'] not in ['satisfied', 'conditional-not-activated'] or not item['evidence']:
            raise ValueError('incomplete scope audit')
        for name in item['evidence']:
            if not Path(name).is_file():
                raise ValueError('scope audit evidence missing: '+name)
    record = read_json(output/'run_identity.json')
    if read_json(output/'run_status.json')['identity'] != record['identity']:
        raise ValueError('run identity mismatch')
    for name, digest in record['input_and_code_hashes'].items():
        if sha256(name) != digest:
            raise ValueError('run identity drift: '+name)
    cache = {}; current_proofs = {name:verify_manifest(Path('research/backtests')/name, cache) for name in FOLDERS}
    if current_proofs != read_json(output/'source_integrity.json')['studies']:
        raise ValueError('source archive proofs changed')
    authorization = read_json(output/'exit_authorization.json')
    if authorization['new_exit_trials'] or authorization['status'] != 'no_new_exit_policy_authorized':
        raise ValueError('unexpected policy authorization')
    checks = read_json(output/'continuous_d23/independent_review.json')
    if checks['status'] != 'passed' or not checks['next_open'] or checks['min_cash'] < 0:
        raise ValueError('continuous ledger not proven')
    followup = read_json(output/'followup_review.json')
    if not followup['no_front_win_rate_or_annualized_claim'] or followup['current_live_predictions_created']:
        raise ValueError('retrospective result mislabeled prospective')
    suites = list(ET.parse(output/'regression.xml').getroot().iter('testsuite'))
    tests = {name:sum(int(x.attrib.get(name,0)) for x in suites) for name in ['tests','failures','errors','skipped']}
    if tests['tests'] < 626 or any(tests[k] for k in ['failures','errors','skipped']):
        raise ValueError('fresh full regression missing')
    source = dict(record['input_and_code_hashes'])
    source.update({str(Path('research/backtests')/name/'manifest.json'):x['manifest_sha256'] for name,x in current_proofs.items()})
    source.update(read_json(output/'overlap_review.json')['source_hashes'])
    source.update(read_json(output/'candidate_recheck.json')['source_hashes'])
    handoff = [Path('docs/quant/strategies/strategy-01-double5-cash-value-breadth')/name
        for name in ['README.md','optimization-plan-2026-10-16.md','optimization-findings-2026-10-17.md']]
    source.update({str(p):sha256(p) for p in handoff})
    code = {str(p):sha256(p) for p in [Path(__file__), Path('tests/quant/research/test_strategy_one_d47_audit.py')]}
    outputs = {p.relative_to(output).as_posix():sha256(p) for p in output.rglob('*') if p.is_file() and p != output/'manifest.json'}
    manifest = dict(status='research_review_complete_not_prospective_validation', formal_strategy='unchanged D23/v3',
        identity=record['identity'], source_hashes=source, code_hashes=code, output_hashes=outputs,
        regression=tests, requirements_checked=len(required), no_new_alpha_or_return_guarantee=True,
        future_observation_status=read_json(output/'frozen_followup.json')['state'],
        research_scope='D44-D47 experiments/conditional authorization, continuation, provenance and next-direction handoff',
        future_performance_validated=False)
    r._write_json(output/'manifest.json', manifest)
    print('[D47] final research archive sealed:',len(outputs),'outputs,',tests,flush=True)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(); parser.add_argument('--archive', action='store_true'); parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.output is not None:
        OUTPUT = args.output
    seal_archive(OUTPUT) if args.archive else run()
