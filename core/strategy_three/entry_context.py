"""Label-free B1 cash/value, historical market context and preselected peers."""
import duckdb
import pandas as pd

from core.quant.research.financial_point_in_time import FINANCIAL_SNAPSHOT_SQL

GROUPS = ('baseline', 'cash', 'market', 'joint')
COHORTS = {'strict_plus_v2': 'legacy_v2', 'strict_four': 'strict_four'}


def cash_context(connection, start, end):
    result = connection.execute(f'''
        WITH facts AS (
            SELECT b.ts_code, b.trade_date, m.index_code AS industry, v.pb,
                f.ann_date, f.end_date, f.q_ocf_to_sales,
                date_diff('day',f.ann_date,b.trade_date) AS financial_age,
                (b.is_entry_eligible AND b.is_tradable AND b.continuous_close>0) AS eligible
            FROM bars b LEFT JOIN raw_daily_valuation v USING(ts_code,trade_date)
            LEFT JOIN raw_industry_member m ON b.ts_code=m.ts_code
                AND m.in_date<=b.trade_date AND (m.out_date IS NULL OR b.trade_date<m.out_date)
            ASOF LEFT JOIN {FINANCIAL_SNAPSHOT_SQL} f
                ON b.ts_code=f.ts_code AND b.trade_date>f.ann_date
            WHERE b.trade_date>=? AND b.trade_date<=?
        ), ranked AS (
            SELECT ts_code,trade_date, percent_rank() OVER (
                PARTITION BY trade_date,industry ORDER BY 1./pb) AS cash_rank,
                count(*) OVER(PARTITION BY trade_date,industry) AS industry_size
            FROM facts WHERE eligible AND industry IS NOT NULL AND industry<>''
                AND pb>0 AND isfinite(pb) AND q_ocf_to_sales>0 AND isfinite(q_ocf_to_sales)
                AND financial_age<=550
        ) SELECT f.*, r.cash_rank, r.industry_size,
            coalesce(r.cash_rank>=.80,false) AS cash_hit
        FROM facts f LEFT JOIN ranked r USING(ts_code,trade_date)
        ORDER BY ts_code,trade_date''', [start, end]).df()
    if result.duplicated(['ts_code','trade_date']).any():
        raise ValueError('overlapping industry or duplicate input facts')
    for field in ('trade_date','ann_date','end_date'):
        result[field] = pd.to_datetime(result[field]).dt.date
    return result


def market_context(raw, calendar):
    dates = pd.DatetimeIndex(calendar)
    if dates.empty or dates.has_duplicates or not dates.is_monotonic_increasing:
        raise ValueError('ordered unique market calendar required')
    frame = raw.copy()
    frame['trade_date'] = pd.to_datetime(frame.trade_date)
    if frame.trade_date.duplicated().any():
        raise ValueError('duplicate market date')
    frame = frame.set_index('trade_date').reindex(dates)
    frame.index.name = 'trade_date'
    frame['change20_5'] = frame.above_ma20_ratio - frame.above_ma20_ratio.shift(5)
    frame['market_a'] = frame.above_ma60_ratio.le(.3113486779233738) & frame.change20_5.gt(0)
    frame['market_b'] = frame.advancer_ratio.ge(.7256424184445597) & frame.above_ma60_ratio.le(.45240184963500213)
    frame['market_hit'] = frame.market_a | frame.market_b
    frame = frame.reset_index()
    frame['trade_date'] = frame.trade_date.dt.date
    return frame


def group_mask(frame, group):
    if group not in GROUPS:
        raise ValueError('unknown entry group')
    mask = pd.Series(True, index=frame.index)
    if group in ('cash','joint'):
        mask &= frame.cash_hit.fillna(False)
    if group in ('market','joint'):
        mask &= frame.market_hit.fillna(False)
    return mask


def match_controls(universe):
    """Three deterministic same-day/industry peers; never inspect outcomes."""
    con = duckdb.connect()
    columns = ['ts_code','trade_date','industry','is_entry_eligible','is_tradable',
               'continuous_close','strict_four','legacy_v2','cash_hit','market_hit']
    try:
        con.register('universe', universe[columns])
        return con.execute('''WITH targets AS (
            SELECT 'strict_plus_v2' AS cohort,ts_code,trade_date,industry,cash_hit,market_hit
                FROM universe WHERE legacy_v2
            UNION ALL SELECT 'strict_four',ts_code,trade_date,industry,cash_hit,market_hit
                FROM universe WHERE strict_four
        ), expanded AS (
            SELECT t.*,g.grp FROM targets t CROSS JOIN (VALUES
                ('baseline'),('cash'),('market'),('joint')) g(grp)
            WHERE (g.grp NOT IN ('cash','joint') OR cash_hit)
              AND (g.grp NOT IN ('market','joint') OR market_hit)
        ), links AS (
            SELECT t.cohort,t.ts_code,t.trade_date,t.grp,p.ts_code AS peer,
                row_number() OVER(PARTITION BY t.cohort,t.ts_code,t.trade_date,t.grp
                    ORDER BY hash(t.ts_code,p.ts_code,t.trade_date,'b1-entry-20261026'),p.ts_code) AS rn
            FROM expanded t LEFT JOIN universe p ON t.trade_date=p.trade_date AND t.industry=p.industry
                AND p.is_entry_eligible AND p.is_tradable AND p.continuous_close>0
                AND NOT p.strict_four AND p.industry IS NOT NULL AND p.industry<>''
                AND (t.grp NOT IN ('cash','joint') OR p.cash_hit)
                AND (t.grp NOT IN ('market','joint') OR p.market_hit)
        ) SELECT cohort,ts_code,trade_date,grp AS "group",count(peer)=3 AS matched,
            max(CASE WHEN rn=1 THEN peer END) AS control_0,
            max(CASE WHEN rn=2 THEN peer END) AS control_1,
            max(CASE WHEN rn=3 THEN peer END) AS control_2
        FROM links WHERE rn<=3 GROUP BY ALL ORDER BY cohort,ts_code,trade_date,grp''').df()
    finally:
        con.close()
