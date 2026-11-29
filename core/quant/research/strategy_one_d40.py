"""D40 executable outcome library; frozen entries, no strategy selection."""
from dataclasses import asdict
from datetime import date
import json
from pathlib import Path
import time
import pandas as pd

from core.quant.config import QuantSettings
from core.quant.contracts import OrderSide
from core.quant.data.repository import QuantRepository
from core.quant.engine.costs import CostModel
from core.quant.research.executable_exit_paths import EntryEpisode, replay_path, mature_episode_ids
from core.quant.research.matrix import ENGINE_BAR_COLUMNS
from core.quant.research.strategy_one_d31 import FROZEN, _write_json
from core.quant.research.strategy_one_unlimited import validate_frozen_inputs, _sha256

OUTPUT = Path('research/backtests/2026-10-10-d40-executable-exit-paths')
SOURCE = Path('research/backtests/2026-10-10-d37-entry-aligned-exit/top3_baseline')
HORIZONS = [3, 5, 10, 20, 40, 60]
SCENARIOS = [f'{mode}_h{h}' for mode in ['pure','risk7'] for h in HORIZONS]


def expected_fill_price(costs, side, raw_price):
    # Broker explicitly casts the Series scalar before Python round(..., 4).
    return costs.fill_price(side,float(raw_price))


def settlement_bound(actions, signal_date, last_day, end):
    if actions.empty:
        return last_day
    records = pd.to_datetime(actions.record_date)
    selected = actions.loc[records.ge(pd.Timestamp(signal_date)) & records.le(pd.Timestamp(last_day))]
    milestones = [pd.Timestamp(d).date() for col in ['ex_date','pay_date','div_listdate']
                  for d in selected[col] if pd.notna(d)]
    return min(end,max([last_day,*milestones]))


def summarize(paths):
    common = mature_episode_ids(paths, date(2100,1,1), SCENARIOS)
    rows = []
    for cohort in ['all_available', 'same_entries']:
        chosen = paths.loc[paths.status.eq('complete')]
        if cohort == 'same_entries':
            chosen = chosen.loc[chosen.episode_id.isin(common)]
        for period, lo, hi in [('full','2016-01-01','2026-12-31'),
                              ('2021_2024','2021-01-01','2024-12-31'),
                              ('2025_2026','2025-01-01','2026-12-31')]:
            part = chosen.loc[chosen.entry_date.between(lo,hi)]
            for scenario, group in part.groupby('scenario'):
                returns = group.economic_return_pct
                positive, negative = returns[returns>0].sum(), -returns[returns<0].sum()
                rows.append(dict(cohort=cohort, period=period, scenario=scenario, count=len(group),
                    win_rate=returns.gt(0).mean(), mean_return_pct=returns.mean(),
                    median_return_pct=returns.median(), p05_return_pct=returns.quantile(.05),
                    profit_factor=positive/negative if negative else None))
    return pd.DataFrame(rows), common


def run():
    started = time.perf_counter()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    settings = QuantSettings.from_env()
    frozen = json.loads(FROZEN.read_text(encoding='utf-8'))
    cache = validate_frozen_inputs(frozen, settings)
    source_manifest = json.loads(SOURCE.parent.joinpath('manifest.json').read_text(encoding='utf-8'))
    for name in ['fills.csv','orders.csv','trades.csv']:
        relative = str(Path('top3_baseline') / name)
        if _sha256(SOURCE/name) != source_manifest['output_hashes'][relative]:
            raise ValueError('frozen original account drift')
    fills = pd.read_csv(SOURCE/'fills.csv')
    orders = pd.read_csv(SOURCE/'orders.csv').set_index('order_id')
    originals = pd.read_csv(SOURCE/'trades.csv')
    buys = fills.loc[fills.side.eq('buy')].copy()
    entries = [EntryEpisode(row.order_id, row.ts_code,
        date.fromisoformat(orders.loc[row.order_id,'signal_date']),
        date.fromisoformat(row.trade_date), int(row.quantity)) for row in buys.itertuples()]
    end = date.fromisoformat(frozen['period']['end'])
    start = min(e.signal_date for e in entries)
    repository = QuantRepository(settings.db_path, read_only=True)
    try:
        bars = repository.load_standard_bars(start,end,sorted(buys.ts_code.unique()))[ENGINE_BAR_COLUMNS]
        calendar = repository.load_trade_dates(start,end)
        actions = repository.load_corporate_actions(start,end)
        data_version = repository.data_version()
    finally:
        repository.close()
    by_code = {code: group.sort_values('trade_date').reset_index(drop=True)
               for code, group in bars.groupby('ts_code')}
    actions_by_code = {code:group for code,group in actions.groupby('ts_code')} if not actions.empty else {}
    costs = CostModel.load_defaults()
    labels, ledgers = [], dict(fills=[], orders=[], actions=[], requests=[])
    audit = dict(next_open=True, buy_parity=True, fees_and_slippage=True, nonnegative_cash=True,
                 original_closed_parity=True, closed_parity_count=0)
    for index, entry in enumerate(entries):
        history = by_code[entry.ts_code]
        future = history.loc[history.trade_date.ge(entry.entry_date)]
        action_frame = actions_by_code.get(entry.ts_code, pd.DataFrame())
        for risk in [False,True]:
            for horizon in HORIZONS:
                # Prespecified 30-observation execution retry budget, not a
                # future return-dependent cut. Extend solely for action settlement.
                last_day = future.iloc[min(len(future)-1,horizon+30-1)].trade_date
                last_day = settlement_bound(action_frame,entry.signal_date,last_day,end)
                path_bars = history.loc[history.trade_date.between(entry.signal_date,last_day)]
                path_calendar = [d for d in calendar if entry.signal_date<=d<=last_day]
                label, result = replay_path(entry,path_bars,path_calendar,action_frame,costs,horizon,risk)
                labels.append(label)
                key = dict(episode_id=entry.episode_id, scenario=label['scenario'])
                for name, items in [('fills',result.fills),('orders',result.orders),('actions',result.corporate_actions)]:
                    ledgers[name].extend([dict(**key, **asdict(item)) for item in items])
                ledgers['requests'].extend([dict(**key, **item) for item in result.path_requests])
                buy = result.fills[0]
                original_buy = buys.loc[buys.order_id.eq(entry.episode_id)].iloc[0]
                for field in ['quantity','price','commission','stamp_duty','transfer_fee','slippage']:
                    audit['buy_parity'] &= abs(getattr(buy,field)-original_buy[field])<1e-7
                order_dates = {o.order_id:o.signal_date for o in result.orders}
                for fill in result.fills:
                    order_id = fill.order_id.split(':r')[0]
                    audit['next_open'] &= fill.trade_date > order_dates[order_id]
                    raw = history.loc[history.trade_date.eq(fill.trade_date)].iloc[0].open
                    expected_cost = costs.costs(fill.side, fill.price,fill.quantity)
                    audit['fees_and_slippage'] &= abs(fill.price-expected_fill_price(costs,fill.side,raw))<1e-7
                    for field in ['commission','stamp_duty','transfer_fee']:
                        audit['fees_and_slippage'] &= abs(getattr(fill,field)-getattr(expected_cost,field))<1e-7
                audit['nonnegative_cash'] &= result.equity_curve.cash.min()>=-1e-7
                if risk and horizon == 20:
                    old = originals.loc[originals.ts_code.eq(entry.ts_code)&originals.entry_date.eq(entry.entry_date.isoformat())]
                    if len(old):
                        row = old.iloc[0]
                        parity = label['status']=='complete' and label['exit_date']==row.exit_date
                        for field in ['quantity_bought','quantity_sold','net_pnl','return_pct']:
                            parity &= abs(label[field]-row[field])<1e-7
                        audit['original_closed_parity'] &= parity
                        audit['closed_parity_count'] += 1
        if (index+1)%50 == 0:
            print(f'[D40] {index+1}/{len(entries)} entries, {time.perf_counter()-started:.0f}s',flush=True)
    if not all(audit[k] for k in ['next_open','buy_parity','fees_and_slippage','nonnegative_cash','original_closed_parity']):
        _write_json(OUTPUT/'failed_audit.json',audit)
        raise ValueError('path execution audit failed')
    if audit['closed_parity_count'] != len(originals):
        raise ValueError('missing original closed reference')
    paths = pd.DataFrame(labels)
    summary, common = summarize(paths)
    paths.to_csv(OUTPUT/'paths.csv',index=False)
    summary.to_csv(OUTPUT/'summary.csv',index=False)
    for name, rows in ledgers.items():
        pd.DataFrame(rows).to_csv(OUTPUT/(name+'.csv'),index=False)
    pd.DataFrame([dict(year=year, count=len(mature_episode_ids(paths,date(year,1,1),SCENARIOS)))
        for year in range(2021,2027)]).to_csv(OUTPUT/'maturity_audit.csv',index=False)
    differences = paths.loc[paths.status.eq('complete') & paths.economic_net_pnl.sub(paths.net_pnl).abs().gt(.011)]
    differences.to_csv(OUTPUT/'cashflow_differences.csv',index=False)
    audit.update(entries=len(entries), paths=len(paths), common_complete_entries=len(common),
        censored_paths=int(paths.status.ne('complete').sum()),
        legacy_cashflow_differences=len(differences),
        cash_tax_approximation=bool(actions.get('cash_div',pd.Series(dtype=float)).isna().any()),
        seconds=time.perf_counter()-started)
    _write_json(OUTPUT/'audit.json',audit)
    _write_json(OUTPUT/'registry.json',dict(scenarios=SCENARIOS, spec_sha256=_sha256(OUTPUT/'SPEC.md'),
        cost_model=costs.to_dict(), original_strategy='D23 unchanged; Top3 research control entries',
        retry_stock_observations=30, label_metric='economic return / buy notional; no portfolio CAGR'))
    manifest = dict(database_version=data_version, period=frozen['period'],
        input_hashes={str(p):_sha256(p) for p in [FROZEN,cache,SOURCE/'fills.csv',SOURCE/'orders.csv',SOURCE/'trades.csv']},
        code_hashes={name:_sha256(Path(__file__).with_name(name))
            for name in ['strategy_one_d40.py','executable_exit_paths.py']},
        execution_code_hashes={str(p):_sha256(p) for p in [Path('core/quant/engine')/name
            for name in ['backtest.py','broker.py','costs.py','corporate_actions.py','portfolio.py','constraints.py']]},
        defaults_sha256=_sha256(Path('config/quant/defaults.json')),
        output_hashes={str(p.relative_to(OUTPUT)):_sha256(p) for p in OUTPUT.rglob('*')
            if p.is_file() and p.name not in ['manifest.json','failed_audit.json']})
    _write_json(OUTPUT/'manifest.json',manifest)
    print('[D40] audited executable paths complete', audit,flush=True)


if __name__ == '__main__':
    run()
