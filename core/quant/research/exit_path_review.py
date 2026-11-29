"""Read-only cross-checks rebuilt from saved D40 ledgers, not summary metrics."""
from pathlib import Path
import json
import pandas as pd
from core.quant.research.strategy_one_unlimited import _sha256


def validate_path_tables(paths, fills, orders, actions, scenarios):
    if paths.duplicated(['episode_id','scenario']).any():
        raise ValueError('duplicate outcome path')
    for _, group in paths.groupby('episode_id'):
        if len(group)!=len(scenarios) or set(group.scenario)!=set(scenarios):
            raise ValueError('missing scenario')
    fills = fills.copy()
    fills['original_order_id'] = fills.order_id.str.split(':r').str[0]
    joined = fills.merge(orders[['episode_id','scenario','order_id','signal_date']],
        left_on=['episode_id','scenario','original_order_id'],
        right_on=['episode_id','scenario','order_id'],validate='many_to_one',suffixes=('','_order'))
    if len(joined)!=len(fills) or not (joined.trade_date>joined.signal_date).all():
        raise ValueError('same-day or unlinked fill')
    by_fill = dict(tuple(fills.groupby(['episode_id','scenario'])))
    by_action = dict(tuple(actions.groupby(['episode_id','scenario']))) if not actions.empty else {}
    compared = 0
    for row in paths.itertuples():
        ledger = by_fill[(row.episode_id,row.scenario)]
        buys = ledger.loc[ledger.side.eq('buy')]
        if len(buys)!=1 or buys.iloc[0].trade_date!=row.entry_date or buys.iloc[0].quantity!=row.quantity_bought:
            raise ValueError('entry drift')
        sold = ledger.loc[ledger.side.eq('sell')]
        if sold.quantity.sum()!=row.quantity_sold:
            raise ValueError('sold quantity drift')
        if row.status!='complete':
            if pd.notna(row.return_pct) or pd.notna(row.economic_return_pct):
                raise ValueError('censored outcome is not null')
            continue
        if row.open_shares!=0 or row.cash_receivable!=0 or sold.empty:
            raise ValueError('false closure')
        cash = ((ledger.side.map({'buy':-1,'sell':1})*ledger.price*ledger.quantity)
                -ledger.commission-ledger.stamp_duty-ledger.transfer_fee).sum()
        action = by_action.get((row.episode_id,row.scenario))
        if action is not None:
            cash += action.cash_amount.sum()
            if action.effective_date.max()>row.maturity_date:
                raise ValueError('immature action outcome')
        if sold.trade_date.max()>row.maturity_date:
            raise ValueError('immature fill outcome')
        notional = buys.iloc[0].price*buys.iloc[0].quantity
        if abs(round(cash,2)-row.economic_net_pnl)>.011 or abs(cash/notional*100-row.economic_return_pct)>1e-8:
            raise ValueError('cashflow label drift')
        compared += 1
    return dict(complete_cashflows_checked=compared, strict_next_open=True,
                censored_is_null=True, all_scenarios_present=True)


def review(output):
    output = Path(output)
    manifest = json.loads((output/'manifest.json').read_text(encoding='utf-8'))
    for name,digest in manifest['output_hashes'].items():
        if name=='independent_review.json':
            continue
        if _sha256(output/name)!=digest:
            raise ValueError('saved output drift: '+name)
    for group in ['input_hashes','execution_code_hashes']:
        for name,digest in manifest[group].items():
            if _sha256(Path(name))!=digest:
                raise ValueError('input or engine drift: '+name)
    for name,digest in manifest['code_hashes'].items():
        if _sha256(Path(__file__).with_name(name))!=digest:
            raise ValueError('research code drift: '+name)
    if _sha256(Path('config/quant/defaults.json'))!=manifest['defaults_sha256']:
        raise ValueError('fee config drift')
    tables = {name:pd.read_csv(output/(name+'.csv')) for name in ['paths','fills','orders','actions']}
    registry = json.loads((output/'registry.json').read_text(encoding='utf-8'))
    if registry['spec_sha256']!=_sha256(output/'SPEC.md'):
        raise ValueError('specification drift')
    audit = validate_path_tables(**tables,scenarios=registry['scenarios'])
    source = pd.read_csv(Path('research/backtests/2026-10-10-d37-entry-aligned-exit/top3_baseline/trades.csv'))
    original = tables['paths'].loc[tables['paths'].scenario.eq('risk7_h20')]
    matched = source.merge(original,on=['ts_code','entry_date'],validate='one_to_one',suffixes=('_old','_path'))
    checks = [matched.status.eq('complete').all(),(matched.exit_date_old==matched.exit_date_path).all()]
    checks.extend(matched[col+'_old'].sub(matched[col+'_path']).abs().lt(1e-7).all()
                  for col in ['quantity_bought','quantity_sold','net_pnl','return_pct'])
    if len(matched)!=len(source) or not all(checks):
        raise ValueError('saved original 20-day reference mismatch')
    audit.update(original_closed_parity_count=len(matched), status='passed',
                 review_code_sha256=_sha256(Path(__file__)))
    return audit
