"""Deterministic point-in-time relation for financial announcements."""

# A company can publish rows for more than one report period on the same
# announcement date. DuckDB ASOF joins only order by ``ann_date`` and may pick
# either tied row unless the source is made unique first. The latest report
# period is the freshest statement available at that timestamp; update_flag is
# a final deterministic tie-break even though the storage primary key normally
# leaves only one row per report period.
FINANCIAL_SNAPSHOT_SQL = """
(
    SELECT * EXCLUDE (_snapshot_rank)
    FROM (
        SELECT
            raw_fina_indicator.*,
            row_number() OVER (
                PARTITION BY ts_code, ann_date
                ORDER BY end_date DESC, update_flag ASC
            ) AS _snapshot_rank
        FROM raw_fina_indicator
    )
    WHERE _snapshot_rank = 1
)
"""
