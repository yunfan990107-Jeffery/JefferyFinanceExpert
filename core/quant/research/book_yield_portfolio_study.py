"""D12A implementability study for a concentrated book-yield portfolio."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from core.quant.data.repository import QuantRepository


STUDY_VERSION = "book-yield-portfolio.d12a.v1"
HOLDINGS = 20
INDUSTRY_CAP = 2
REBALANCE_SESSIONS = 20
SEED = 7


def _tie_break(when: pd.Timestamp, ts_code: str, seed: int = SEED) -> str:
    return hashlib.sha256(f"{when.date()}|{ts_code}|{seed}".encode()).hexdigest()


def select_portfolio(
    frame: pd.DataFrame,
    when: pd.Timestamp,
    *,
    holdings: int = HOLDINGS,
    industry_cap: int = INDUSTRY_CAP,
) -> pd.DataFrame:
    required = {"ts_code", "industry", "factor_score"}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"missing portfolio selection columns: {sorted(missing)}")
    candidates = frame.loc[
        pd.to_numeric(frame.factor_score, errors="coerce").ge(0.80)
    ].copy()
    candidates["tie_break"] = [
        _tie_break(pd.Timestamp(when), str(code)) for code in candidates.ts_code
    ]
    candidates = candidates.sort_values(
        ["factor_score", "tie_break"], ascending=[False, True], kind="mergesort"
    )
    selected: list[int] = []
    industry_counts: dict[str, int] = {}
    for index, row in candidates.iterrows():
        industry = str(row.industry)
        if industry_counts.get(industry, 0) >= industry_cap:
            continue
        selected.append(index)
        industry_counts[industry] = industry_counts.get(industry, 0) + 1
        if len(selected) >= holdings:
            break
    return candidates.loc[selected].reset_index(drop=True)


def compound_metrics(
    returns: pd.Series,
    *,
    periods_per_year: float = 252.0 / REBALANCE_SESSIONS,
) -> dict[str, float]:
    values = pd.to_numeric(returns, errors="coerce").dropna() / 100.0
    if values.empty:
        return {key: float("nan") for key in (
            "cumulative_return_pct", "cagr_pct", "max_drawdown_pct",
            "win_rate", "profit_factor", "sharpe",
        )}
    wealth = (1.0 + values).cumprod()
    cumulative = float(wealth.iloc[-1] - 1.0)
    years = len(values) / periods_per_year
    cagr = float(wealth.iloc[-1] ** (1.0 / years) - 1.0) if years > 0 and wealth.iloc[-1] > 0 else -1.0
    curve = pd.concat([pd.Series([1.0]), wealth], ignore_index=True)
    drawdown = curve / curve.cummax() - 1.0
    gains = float(values[values > 0].sum())
    losses = float(-values[values < 0].sum())
    profit_factor = gains / losses if losses > 0 else (float("inf") if gains > 0 else float("nan"))
    volatility = float(values.std(ddof=1))
    sharpe = float(values.mean() / volatility * np.sqrt(periods_per_year)) if volatility > 0 else float("nan")
    return {
        "cumulative_return_pct": cumulative * 100.0,
        "cagr_pct": cagr * 100.0,
        "max_drawdown_pct": float(drawdown.min() * 100.0),
        "win_rate": float(values.gt(0).mean()),
        "profit_factor": profit_factor,
        "sharpe": sharpe,
    }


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
                """
                WITH base AS (
                    SELECT p.ts_code, CAST(p.trade_date AS DATE) trade_date,
                           p.industry, p.slot_return, p.market_excess,
                           1.0 / v.pb AS book_yield
                    FROM read_parquet(?) p
                    JOIN _rebalance_dates r
                      ON CAST(p.trade_date AS DATE) = r.trade_date
                    JOIN raw_daily_valuation v
                      ON p.ts_code = v.ts_code
                     AND CAST(p.trade_date AS DATE) = v.trade_date
                    WHERE v.pb > 0 AND p.slot_return IS NOT NULL
                )
                SELECT *, percent_rank() OVER (
                    PARTITION BY trade_date, industry ORDER BY book_yield
                ) factor_score
                FROM base
                ORDER BY trade_date, industry, factor_score DESC, ts_code
                """,
                [str(panel)],
            ).df()
            connection.unregister("_rebalance_dates")
            parts.append(scored)
    finally:
        connection.close()
    result = pd.concat(parts, ignore_index=True)
    result["trade_date"] = pd.to_datetime(result.trade_date)
    return result


def run_study(
    database: Path,
    d6_manifest: Path,
    d11_manifest: Path,
    output: Path,
) -> dict[str, object]:
    d6 = json.loads(d6_manifest.read_text(encoding="utf-8"))
    d11 = json.loads(d11_manifest.read_text(encoding="utf-8"))
    if "book_yield" not in d11.get("confirmed_factors", []):
        raise ValueError("D11 must confirm book_yield")
    repository = QuantRepository(database, read_only=True)
    try:
        calendar = pd.DatetimeIndex(
            repository.load_trade_dates(
                pd.Timestamp("2016-01-01").date(),
                pd.Timestamp("2026-08-27").date(),
            )
        )
    finally:
        repository.close()
    rebalance_dates = list(calendar[::REBALANCE_SESSIONS])
    candidates = build_rebalance_candidates(database, Path(d6["cache"]), rebalance_dates)
    selected_parts: list[pd.DataFrame] = []
    period_rows: list[dict[str, object]] = []
    for when, group in candidates.groupby("trade_date", sort=True):
        selected = select_portfolio(group, pd.Timestamp(when))
        if selected.empty:
            continue
        selected_parts.append(selected)
        portfolio_return = float(selected.slot_return.mean())
        market_return = float((group.slot_return - group.market_excess).median())
        period_rows.append(
            {
                "trade_date": pd.Timestamp(when),
                "period": "discovery" if pd.Timestamp(when).year <= 2020 else "confirmation",
                "holdings": int(len(selected)),
                "industries": int(selected.industry.nunique()),
                "portfolio_return": portfolio_return,
                "market_return": market_return,
                "excess_return": portfolio_return - market_return,
            }
        )
    periods = pd.DataFrame(period_rows)
    selected = pd.concat(selected_parts, ignore_index=True)
    metrics: dict[str, object] = {}
    for period in ("discovery", "confirmation", "all"):
        subset = periods if period == "all" else periods.loc[periods.period.eq(period)]
        portfolio = compound_metrics(subset.portfolio_return)
        benchmark = compound_metrics(subset.market_return)
        excess = compound_metrics(subset.excess_return)
        metrics[period] = {
            "portfolio": portfolio,
            "benchmark": benchmark,
            "excess": excess,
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
        "passed": bool(not periods.empty and not selected.empty and periods.trade_date.is_unique),
        "periods": int(len(periods)),
        "holding_rows": int(len(selected)),
        "duplicate_periods": int(periods.trade_date.duplicated().sum()),
        "gates": gates,
        "strategy_gate_passed": bool(all(gates.values())),
    }
    output.mkdir(parents=True, exist_ok=True)
    periods.to_csv(output / "periods.csv", index=False)
    yearly.to_csv(output / "yearly.csv", index=False)
    selected.to_parquet(output / "holdings.parquet", index=False, compression="zstd")
    (output / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    (output / "audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest = {
        "version": STUDY_VERSION,
        "status": "complete",
        "inputs": {"d6": d6["signature"], "d11": d11["signature"]},
        "rules": {"holdings": HOLDINGS, "industry_cap": INDUSTRY_CAP, "rebalance_sessions": REBALANCE_SESSIONS, "threshold": 0.80, "seed": SEED},
        "audit": audit,
        "evidence_status": "retrospective implementability study; not an untouched validation set",
    }
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"stage": "complete", "strategy_gate_passed": audit["strategy_gate_passed"]}, ensure_ascii=False), flush=True)
    return {"periods": periods, "yearly": yearly, "holdings": selected, "metrics": metrics, "audit": audit}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--d6-manifest", required=True, type=Path)
    parser.add_argument("--d11-manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    values = parser.parse_args()
    run_study(values.db, values.d6_manifest, values.d11_manifest, values.output)


if __name__ == "__main__":
    main()
