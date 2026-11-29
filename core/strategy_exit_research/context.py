"""Point-in-time industry baskets; no future event/return labels in membership."""
from datetime import date
import math

import duckdb
import pandas as pd

from core.strategy_three.calendar_study import checked_parts
from core.strategy_resonance.inputs import ROOT, THREE, BUNDLE, SNAPSHOT, read_json, verify_ids
from core.strategy_exit_research.study import OUT
from core.strategy_two.inputs import _write_json, sha256_file


def relative_return(code, industry, days, stock_return, aggregates, own):
    if not days or not industry or not math.isfinite(stock_return):
        return None
    value = 1.
    for day in days:
        pair = aggregates.get((industry, day))
        if pair is None:
            return None
        count, total = pair
        member = own.get((code, day))
        if member is not None and member[0] == industry:
            count, total = count-1, total-member[1]
        if count<5:
            return None
        value *= 1+total/count
    return stock_return-(value-1)


def run():
    output = OUT/'context-v1'
    if output.exists():
        raise FileExistsError('fresh context required')
    ids = {}
    _, q = checked_parts(BUNDLE, 'parts', ids)
    _, warm = checked_parts(THREE/'perfect-b1-v2', 'warmup_parts', ids)
    _, context = checked_parts(THREE/'entry-quality-v2', 'context_parts', ids)
    for p in (SNAPSHOT/'context.json', OUT/'PLAN.md', __file__):
        ids[str(p)] = sha256_file(p)
    output.mkdir()
    con = duckdb.connect()
    con.execute('SET threads=4'); con.execute("SET memory_limit='3GB'")
    try:
        con.read_parquet(q).create_view('q')
        con.read_parquet(warm).create_view('warm')
        con.read_parquet(context).create_view('ctx')
        cal = pd.DataFrame(dict(trade_date=[date.fromisoformat(d) for d in read_json(SNAPSHOT/'context.json')['calendar']]))
        cal['ordinal'] = range(len(cal))
        con.register('calendar', cal)
        con.execute('''CREATE TEMP TABLE history AS SELECT ts_code,trade_date,continuous_close FROM warm
                       UNION ALL SELECT ts_code,trade_date,continuous_close FROM q''')
        con.execute('''CREATE TEMP TABLE rolling AS SELECT *,
                       lag(continuous_close) OVER w previous_close,lag(trade_date) OVER w previous_day,
                       avg(continuous_close) OVER (PARTITION BY ts_code ORDER BY trade_date ROWS BETWEEN 59 PRECEDING AND CURRENT ROW) ma60,
                       count(*) OVER (PARTITION BY ts_code ORDER BY trade_date ROWS BETWEEN 59 PRECEDING AND CURRENT ROW) observations
                       FROM history WINDOW w AS (PARTITION BY ts_code ORDER BY trade_date)''')
        con.execute('''CREATE TEMP TABLE panel AS SELECT q.ts_code,q.trade_date,c.industry,r.continuous_close,r.ma60,r.observations,
                       r.continuous_close/r.previous_close-1 AS daily_return,
                       k.ordinal-k0.ordinal AS gap,
                       q.is_entry_eligible AND q.is_tradable AND q.research_eligible AND NOT q.is_st_approx AS eligible
                       FROM q JOIN rolling r USING(ts_code,trade_date)
                       JOIN ctx c USING(ts_code,trade_date) JOIN calendar k USING(trade_date)
                       LEFT JOIN calendar k0 ON r.previous_day=k0.trade_date''')
        market = con.execute('''SELECT trade_date,avg(CASE WHEN continuous_close>ma60 THEN 1.0 ELSE 0.0 END) breadth60,
                    count(*) members FROM panel WHERE eligible AND observations>=60 GROUP BY trade_date ORDER BY trade_date''').df()
        daily = con.execute('''SELECT trade_date,industry,count(*) members,sum(daily_return) return_sum
                     FROM panel WHERE eligible AND gap=1 AND isfinite(daily_return) AND industry IS NOT NULL AND industry<>''
                     GROUP BY trade_date,industry ORDER BY trade_date,industry''').df()
        states = pd.read_parquet(OUT/'core-v1/slip10/states.parquet')
        other = pd.read_parquet(OUT/'core-v1/slip20/states.parquet')
        codes = pd.concat([states[['ts_code']],other[['ts_code']]]).drop_duplicates()
        con.register('wanted_codes',codes)
        own = con.execute('''SELECT ts_code,trade_date,industry,daily_return,
                    eligible AND gap=1 AND isfinite(daily_return) AS basket_member
                    FROM panel WHERE ts_code IN (SELECT ts_code FROM wanted_codes)''').df()
        for name, frame in [('industry',daily),('market',market),('own',own)]:
            frame.to_parquet(output/(name+'.parquet'),index=False)
        assert len(market)==len(cal)
        verify_ids(ids)
        _write_json(output/'manifest.json',dict(status='complete',source_hashes=ids,
            industry_rows=len(daily),market_days=len(market),own_rows=len(own),
            artifacts={p.name:sha256_file(p) for p in output.glob('*.parquet')}))
        print('D57 point-in-time context',len(daily),len(market),len(own),flush=True)
    finally:
        con.close()


if __name__ == '__main__':
    run()
