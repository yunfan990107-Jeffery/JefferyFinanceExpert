"""D13C implementability study for positive-cash low-PB portfolios."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from core.quant.data.repository import QuantRepository
from core.quant.research.book_yield_portfolio_study import (
    HOLDINGS,
    INDUSTRY_CAP,
    REBALANCE_SESSIONS,
    SEED,
    compound_metrics,
    select_portfolio,
)
from core.quant.research.financial_point_in_time import FINANCIAL_SNAPSHOT_SQL


FACTOR_ID = "book_positive_cash"
MAX_FINANCIAL_AGE_DAYS = 550
STUDY_VERSION = "cash-value-portfolio.d13c.v1"


def build_rebalance_candidates(
    database: str | Path,
    d6_cache: str | Path,
    rebalance_dates: list[pd.Timestamp],
) -> pd.DataFrame:
    parts: list[pd.DataFrame] = []
    connection = duckdb.connect(str(database), read_only=True)
    try:
        for year, dates in pd.Series(rebalance_dates).groupby(
            pd.DatetimeIndex(rebalance_dates).year
        ):
            panel = Path(d6_cache) / f"panel-{int(year)}.parquet"
            connection.register(
                "_rebalance_dates",
                pd.DataFrame({"trade_date": pd.to_datetime(list(dates)).date}),
            )
            scored = connection.execute(
                f"""
                WITH point_in_time AS (
                    SELECT
                        p.ts_code,
                        CAST(p.trade_date AS DATE) trade_date,
                        p.industry,
                        p.slot_return,
                        p.market_excess,
                        1.0 / v.pb AS factor_value,
                        f.q_ocf_to_sales,
                        date_diff(
                            'day', f.ann_date, CAST(p.trade_date AS DATE)
                        ) AS financial_age_days
                    FROM read_parquet(?) p
                    JOIN _rebalance_dates r
                      ON CAST(p.trade_date AS DATE) = r.trade_date
                    JOIN raw_daily_valuation v
                      ON p.ts_code = v.ts_code
                     AND CAST(p.trade_date AS DATE) = v.trade_date
                    ASOF LEFT JOIN {FINANCIAL_SNAPSHOT_SQL} f
                      ON p.ts_code = f.ts_code
                     AND CAST(p.trade_date AS DATE) > f.ann_date
                    WHERE v.pb > 0 AND p.slot_return IS NOT NULL
                ),
                eligible AS (
                    SELECT *
                    FROM point_in_time
                    WHERE q_ocf_to_sales > 0
                      AND financial_age_days <= ?
                )
                SELECT *, percent_rank() OVER (
                    PARTITION BY trade_date, industry ORDER BY factor_value
                ) factor_score
                FROM eligible
                ORDER BY trade_date, industry, factor_score DESC, ts_code
                """,
                [str(panel), MAX_FINANCIAL_AGE_DAYS],
            ).df()
            connection.unregister("_rebalance_dates")
            parts.append(scored)
    finally:
        connection.close()
    if not parts:
        return pd.DataFrame()
    result = pd.concat(parts, ignore_index=True)
    result["trade_date"] = pd.to_datetime(result.trade_date)
    return result


def run_study(
    database: Path,
    d6_manifest: Path,
    d13_manifest: Path,
    output: Path,
) -> dict[str, object]:
    d6 = json.loads(d6_manifest.read_text(encoding="utf-8"))
    d13 = json.loads(d13_manifest.read_text(encoding="utf-8"))
    if d6.get("status") != "complete" or not d6.get("audit", {}).get("passed"):
        raise ValueError("D6 must be complete and audited")
    if FACTOR_ID not in d13.get("confirmed_factors", []):
        raise ValueError(f"D13 must confirm {FACTOR_ID}")
    repository = QuantRepository(database, read_only=True)
    try:
        calendar = pd.DatetimeIndex(repository.load_trade_dates(
            pd.Timestamp("2016-01-01").date(),
            pd.Timestamp("2026-08-27").date(),
        ))
    finally:
        repository.close()
    rebalance_dates = list(calendar[::REBALANCE_SESSIONS])
    candidates = build_rebalance_candidates(
        database, Path(d6["cache"]), rebalance_dates
    )
    selected_parts: list[pd.DataFrame] = []
    period_rows: list[dict[str, object]] = []
    for when, group in candidates.groupby("trade_date", sort=True):
        selected = select_portfolio(group, pd.Timestamp(when))
        if selected.empty:
            continue
        selected_parts.append(selected)
        portfolio_return = float(selected.slot_return.mean())
        market_return = float((group.slot_return - group.market_excess).median())
        period_rows.append({
            "trade_date": pd.Timestamp(when),
            "period": "discovery" if pd.Timestamp(when).year <= 2020 else "confirmation",
            "holdings": int(len(selected)),
            "industries": int(selected.industry.nunique()),
            "portfolio_return": portfolio_return,
            "market_return": market_return,
            "excess_return": portfolio_return - market_return,
        })
    periods = pd.DataFrame(period_rows)
    selected = pd.concat(selected_parts, ignore_index=True)
    metrics: dict[str, object] = {}
    for period in ("discovery", "confirmation", "all"):
        subset = periods if period == "all" else periods.loc[periods.period.eq(period)]
        portfolio = compound_metrics(subset.portfolio_return)
        benchmark = compound_metrics(subset.market_return)
        excess = compound_metrics(subset.excess_return)
        metrics[period] = {
            "portfolio": portfolio, "benchmark": benchmark, "excess": excess,
            "cagr_spread_pct": portfolio["cagr_pct"] - benchmark["cagr_pct"],
            "periods": int(len(subset)),
        }
    yearly = (
        periods.assign(year=periods.trade_date.dt.year)
        .groupby("year", as_index=False)
        .agg(
            periods=("excess_return", "size"),
            portfolio_return=("portfolio_return", lambda s: (np.prod(1 + s / 100) - 1) * 100),
            market_return=("market_return", lambda s: (np.prod(1 + s / 100) - 1) * 100),
            excess_return=("excess_return", lambda s: (np.prod(1 + s / 100) - 1) * 100),
        )
    )
    confirmation_years = yearly.loc[yearly.year.ge(2021)]
    gates = {
        "confirmation_cagr_spread_gt_3pp": metrics["confirmation"]["cagr_spread_pct"] > 3.0,
        "confirmation_positive_excess_years_5_of_6": int(confirmation_years.excess_return.gt(0).sum()) >= 5,
        "confirmation_max_drawdown_at_least_minus_35": metrics["confirmation"]["portfolio"]["max_drawdown_pct"] >= -35.0,
        "confirmation_profit_factor_gt_1_10": metrics["confirmation"]["portfolio"]["profit_factor"] > 1.10,
        "full_holdings_every_period": bool(periods.holdings.eq(HOLDINGS).all()),
    }
    audit = {
        "passed": bool(
            not periods.empty and not selected.empty
            and periods.trade_date.is_unique
        ),
        "periods": int(len(periods)),
        "holding_rows": int(len(selected)),
        "duplicate_periods": int(periods.trade_date.duplicated().sum()),
        "gates": gates,
        "strategy_gate_passed": bool(all(gates.values())),
    }
    output.mkdir(parents=True, exist_ok=True)
    periods.to_csv(output / "periods.csv", index=False)
    yearly.to_csv(output / "yearly.csv", index=False)
    selected.to_parquet(
        output / "holdings.parquet", index=False, compression="zstd"
    )
    (output / "metrics.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (output / "audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    manifest = {
        "version": STUDY_VERSION,
        "status": "complete",
        "inputs": {"d6": d6["signature"], "d13": d13["signature"]},
        "rules": {
            "factor": FACTOR_ID, "holdings": HOLDINGS,
            "industry_cap": INDUSTRY_CAP,
            "rebalance_sessions": REBALANCE_SESSIONS,
            "threshold": 0.80, "seed": SEED,
            "max_financial_age_days": MAX_FINANCIAL_AGE_DAYS,
        },
        "audit": audit,
        "evidence_status": (
            "retrospective implementability study; not an untouched validation set"
        ),
    }
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({
        "stage": "complete", "strategy_gate_passed": audit["strategy_gate_passed"],
    }, ensure_ascii=False), flush=True)
    return {
        "periods": periods, "yearly": yearly, "holdings": selected,
        "metrics": metrics, "audit": audit,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--d6-manifest", required=True, type=Path)
    parser.add_argument("--d13-manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    values = parser.parse_args()
    run_study(
        values.db, values.d6_manifest, values.d13_manifest, values.output
    )


if __name__ == "__main__":
    main()
