"""Recompute D42 cashflows and original references from archived chunks."""
from pathlib import Path
import json
import pandas as pd
from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository
from core.quant.engine.costs import CostModel
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.strategy_one_d42 import OUTPUT,SOURCE
from core.quant.research.expanded_exit_paths import read_chunk,SCENARIOS
from core.quant.research.exit_path_review import validate_path_tables


def assert_same_paths(consolidated,chunked):
    left,right=consolidated.copy(),chunked.copy()
    # A full Parquet file infers nullable text for censor_reason, whereas
    # early all-null chunks retain object. Normalize only known text fields.
    for column in ['episode_id','ts_code','signal_date','entry_date','scenario','status',
                   'censor_reason','exit_date','maturity_date','exit_reason']:
        if column in left:
            left[column]=left[column].astype('string')
            right[column]=right[column].astype('string')
    pd.testing.assert_frame_equal(left,right,check_exact=True)


def review():
    registry=json.loads((OUTPUT/'registry.json').read_text(encoding='utf-8'))
    identity=registry['identity']
    for group in ['input_hashes','code_hashes']:
        for name,digest in registry[group].items():
            if r._sha256(Path(name))!=digest:raise ValueError('frozen dependency drift: '+name)
    if r._sha256(OUTPUT/'SPEC.md')!=registry['spec_sha256']:raise ValueError('specification drift')
    root=OUTPUT/'chunks'/identity[:16]
    consolidated=pd.read_parquet(OUTPUT/'paths.parquet')
    all_paths=[];all_fills=[];checked=0;chunk_count=0
    for folder in sorted(root.iterdir()):
        tables=read_chunk(folder,identity)
        if tables is None:raise ValueError('unfinished checkpoint')
        for name in ['fills','orders','actions']:
            for column in ['trade_date','signal_date','target_date','effective_date']:
                if column in tables[name]:
                    tables[name][column]=pd.to_datetime(tables[name][column]).dt.strftime('%Y-%m-%d')
        report=validate_path_tables(tables['paths'],tables['fills'],tables['orders'],tables['actions'],SCENARIOS)
        checked+=report['complete_cashflows_checked'];chunk_count+=1
        all_paths.append(tables['paths']);all_fills.append(tables['fills'])
    saved=pd.concat(all_paths,ignore_index=True)
    assert_same_paths(consolidated.drop(columns='source_parity'),saved)
    original=pd.read_csv(SOURCE/'trades.csv').rename(columns={'entry_order_id':'episode_id'})
    risk=saved.loc[saved.scenario.eq('risk7_h20')]
    matched=original.merge(risk,on='episode_id',validate='one_to_one',suffixes=('_old','_new'))
    parity=matched.status.eq('complete') & matched.exit_date_old.eq(matched.exit_date_new)
    for column in ['quantity_bought','quantity_sold','net_pnl','return_pct']:
        parity &= matched[column+'_old'].sub(matched[column+'_new']).abs().lt(1e-7)
    declared=consolidated.loc[consolidated.scenario.eq('risk7_h20')].set_index('episode_id').source_parity
    if len(matched)!=len(original) or not declared.loc[matched.episode_id].to_numpy().tolist()==parity.to_numpy().tolist():
        raise ValueError('source-parity declaration differs')
    fills=pd.concat(all_fills,ignore_index=True)
    buys=fills.loc[fills.side.eq('buy')]
    source_buys=pd.read_csv(SOURCE/'fills.csv').loc[lambda f:f.side.eq('buy')]
    linked=buys.merge(source_buys,left_on='episode_id',right_on='order_id',validate='many_to_one',suffixes=('_new','_old'))
    if len(linked)!=len(buys):raise ValueError('unlinked original buy')
    for col in ['quantity','price','commission','stamp_duty','transfer_fee','slippage']:
        if not linked[col+'_new'].sub(linked[col+'_old']).abs().lt(1e-7).all():raise ValueError('saved buy drift')
    repo=QuantRepository(QuantSettings.from_env().db_path,read_only=True)
    try:
        bars=repo.load_standard_bars(pd.Timestamp(registry['period']['start']).date(),
            pd.Timestamp(registry['period']['end']).date(),sorted(fills.ts_code.unique()))[['ts_code','trade_date','open']]
    finally:repo.close()
    bars['trade_date']=pd.to_datetime(bars.trade_date).dt.strftime('%Y-%m-%d')
    priced=fills.merge(bars,on=['ts_code','trade_date'],validate='many_to_one')
    if len(priced)!=len(fills):raise ValueError('missing fill reference bars')
    costs=CostModel(**registry['costs'])
    from core.quant.contracts import OrderSide
    for row in priced.itertuples():
        side=OrderSide(row.side)
        if abs(row.price-costs.fill_price(side,float(row.open)))>1e-7:raise ValueError('saved open/slippage mismatch')
        expected=costs.costs(side,float(row.price),int(row.quantity))
        for field in ['commission','stamp_duty','transfer_fee']:
            if abs(getattr(row,field)-getattr(expected,field))>1e-7:raise ValueError('saved fee mismatch')
    report=dict(status='passed',chunks=chunk_count,paths=len(saved),cashflows_checked=checked,
        fills_priced=len(priced),buy_copies_checked=len(linked),original_closed_compared=len(matched),
        original_closed_matched=int(parity.sum()),original_closed_mismatched=int((~parity).sum()),
        identity=identity,review_code_sha256=r._sha256(Path(__file__)))
    r._write_json(OUTPUT/'independent_path_review.json',report)
    print('[D42 review]',report,flush=True)
    return report


if __name__=='__main__':review()
