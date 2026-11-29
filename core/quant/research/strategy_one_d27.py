"""D27 retrospective robustness audit for the official D23 strategy."""

from __future__ import annotations

import argparse
from datetime import date
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd

from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository
from core.quant.research.cash_breadth_reversal_backtest import _json_safe
from core.quant.research.strategy_one_d25 import D23_OFFICIAL_ID


STUDY_VERSION = "strategy-one-optimization.d27.v1"


def concentration_metrics(trades: pd.DataFrame) -> dict[str, float]:
    pnl = pd.to_numeric(trades["net_pnl"], errors="coerce").dropna()
    total = float(pnl.sum())
    winners = pnl.loc[pnl.gt(0)].sort_values(ascending=False)
    result: dict[str, float] = {
        "total_net_pnl": total,
        "positive_net_pnl": float(winners.sum()),
        "negative_net_pnl": float(pnl.loc[pnl.lt(0)].sum()),
    }
    for count in (1, 5, 10, 20, 50):
        top = float(winners.head(count).sum())
        result[f"top_{count}_share_total_net_pnl"] = (
            top / total if total > 0 else float("nan")
        )
        result[f"top_{count}_share_positive_net_pnl"] = (
            top / float(winners.sum()) if float(winners.sum()) > 0 else float("nan")
        )
        result[f"remaining_net_pnl_after_top_{count}"] = total - top
    return result


def _sample_metrics(returns: np.ndarray) -> dict[str, float]:
    wealth = np.cumprod(1.0 + returns)
    annualized = float(wealth[-1] ** (252.0 / len(returns)) - 1.0)
    std = float(np.std(returns, ddof=1))
    sharpe = float(np.mean(returns) / std * np.sqrt(252.0)) if std > 0 else float("nan")
    peaks = np.maximum.accumulate(wealth)
    max_drawdown = float(np.max(1.0 - wealth / peaks))
    return {
        "annualized_return": annualized,
        "sharpe": sharpe,
        "max_drawdown": max_drawdown,
    }


def moving_block_bootstrap(
    returns: pd.Series,
    *,
    block_size: int = 20,
    samples: int = 1_000,
    seed: int = 20260923,
) -> pd.DataFrame:
    values = pd.to_numeric(returns, errors="coerce").dropna().to_numpy(dtype=float)
    if len(values) < block_size:
        raise ValueError("D27 bootstrap requires at least one complete block")
    generator = np.random.default_rng(seed)
    starts = np.arange(0, len(values) - block_size + 1)
    block_count = int(np.ceil(len(values) / block_size))
    rows: list[dict[str, float]] = []
    for _ in range(samples):
        selected = generator.choice(starts, size=block_count, replace=True)
        sample = np.concatenate([values[index : index + block_size] for index in selected])[: len(values)]
        rows.append(_sample_metrics(sample))
    return pd.DataFrame(rows)


def evaluate_robustness(metrics: Mapping[str, Any]) -> dict[str, Any]:
    gates = {
        "discovery_annualized_gt_10pct": float(metrics["discovery_annualized_return"]) > 0.10,
        "confirmation_annualized_gt_10pct": float(metrics["confirmation_annualized_return"]) > 0.10,
        "final_annualized_gt_10pct": float(metrics["final_annualized_return"]) > 0.10,
        "positive_trade_pnl_years_ge_9": int(metrics["positive_trade_pnl_years"]) >= 9,
        "year_count_eq_11": int(metrics["year_count"]) == 11,
        "top_1_share_le_25pct": float(metrics["top_1_share_total_net_pnl"]) <= 0.25,
        "top_5_share_le_50pct": float(metrics["top_5_share_total_net_pnl"]) <= 0.50,
        "top_10_share_le_70pct": float(metrics["top_10_share_total_net_pnl"]) <= 0.70,
        "remaining_after_top_10_positive": float(metrics["remaining_net_pnl_after_top_10"]) > 0,
        "max_industry_share_le_35pct": float(metrics["max_industry_share_positive_pnl"]) <= 0.35,
        "bootstrap_q10_positive": float(metrics["bootstrap_annualized_return_q10"]) > 0,
        "bootstrap_probability_gt_10pct_ge_50pct": float(metrics["bootstrap_probability_annualized_gt_10pct"]) >= 0.50,
    }
    return {"passed": bool(all(gates.values())), "gates": gates}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def resolve_historical_industries(
    intervals: pd.DataFrame,
    trades: pd.DataFrame,
) -> pd.Series:
    """Resolve half-open point-in-time industry intervals for trade signals."""

    intervals = intervals.copy()
    intervals["in_date"] = pd.to_datetime(intervals["in_date"]).dt.date
    intervals["out_date"] = pd.to_datetime(intervals["out_date"]).dt.date
    grouped = {str(code): frame for code, frame in intervals.groupby("ts_code", sort=False)}
    values: list[str] = []
    for row in trades.itertuples(index=False):
        signal_date = pd.Timestamp(row.signal_date).date()
        candidates = grouped.get(str(row.ts_code))
        industry = "UNKNOWN"
        if candidates is not None:
            match = candidates.loc[
                candidates["in_date"].le(signal_date)
                & (candidates["out_date"].isna() | candidates["out_date"].gt(signal_date))
            ]
            if len(match) == 1:
                industry = str(match.iloc[0]["index_code"])
        values.append(industry)
    return pd.Series(values, index=trades.index, dtype="object")


def _historical_industries(repository: QuantRepository, trades: pd.DataFrame) -> pd.Series:
    codes = sorted(trades["ts_code"].astype(str).unique())
    placeholders = ", ".join("?" for _ in codes)
    intervals = repository.connection.execute(
        "SELECT ts_code, index_code, in_date, out_date FROM raw_industry_member "
        f"WHERE ts_code IN ({placeholders}) ORDER BY ts_code, in_date",
        codes,
    ).df()
    return resolve_historical_industries(intervals, trades)


def _yearly_rows(equity: pd.DataFrame, trades: pd.DataFrame) -> pd.DataFrame:
    work = equity.copy()
    work["trade_date"] = pd.to_datetime(work["trade_date"])
    work["daily_return"] = pd.to_numeric(work["equity"], errors="coerce").pct_change(fill_method=None).fillna(0.0)
    trade_year = pd.to_datetime(trades["exit_date"]).dt.year
    rows: list[dict[str, Any]] = []
    for year, frame in work.groupby(work.trade_date.dt.year, sort=True):
        returns = frame["daily_return"].to_numpy(dtype=float)
        metrics = _sample_metrics(returns)
        year_trades = trades.loc[trade_year.eq(year)]
        rows.append(
            {
                "year": int(year),
                "portfolio_return": float(np.prod(1.0 + returns) - 1.0),
                "portfolio_max_drawdown": metrics["max_drawdown"],
                "trade_count": int(len(year_trades)),
                "trade_net_pnl": float(year_trades["net_pnl"].sum()),
                "event_win_rate": float(pd.to_numeric(year_trades["return_pct"], errors="coerce").gt(0).mean()),
            }
        )
    return pd.DataFrame(rows)


def run_study(
    *,
    output: Path,
    d24_manifest: Path,
    settings: QuantSettings | None = None,
) -> dict[str, Any]:
    settings = settings or QuantSettings.from_env()
    d24 = json.loads(d24_manifest.read_text(encoding="utf-8"))
    if (
        d24.get("status") != "complete"
        or not d24.get("audit", {}).get("passed")
        or d24.get("audit", {}).get("decisions", {}).get("official_strategy") != D23_OFFICIAL_ID
    ):
        raise ValueError("D24 manifest must preserve audited D23")
    candidate = d24_manifest.parent / "candidates" / "d23_baseline"
    trades_path = candidate / "trades.csv"
    equity_path = candidate / "equity.csv"
    trades = pd.read_csv(trades_path)
    equity = pd.read_csv(equity_path)
    if len(trades) != 577:
        raise ValueError("D27 requires the frozen 577 D23 episodes")

    repository = QuantRepository(settings.db_path, read_only=True)
    try:
        trades["index_code"] = _historical_industries(repository, trades)
        yearly = _yearly_rows(equity, trades)
        concentration = concentration_metrics(trades)
        positive = trades.loc[trades.net_pnl.gt(0)].copy()
        positive_total = float(positive.net_pnl.sum())
        industry = (
            trades.groupby("index_code", dropna=False)
            .agg(trade_count=("net_pnl", "size"), net_pnl=("net_pnl", "sum"))
            .reset_index()
        )
        industry_positive = positive.groupby("index_code").net_pnl.sum()
        industry["positive_net_pnl"] = industry.index_code.map(industry_positive).fillna(0.0)
        industry["share_positive_net_pnl"] = industry.positive_net_pnl / positive_total
        industry = industry.sort_values("positive_net_pnl", ascending=False)
        stocks = (
            trades.groupby("ts_code")
            .agg(trade_count=("net_pnl", "size"), net_pnl=("net_pnl", "sum"))
            .reset_index()
            .sort_values("net_pnl", ascending=False)
        )

        work = equity.copy()
        work["daily_return"] = pd.to_numeric(work["equity"], errors="coerce").pct_change(fill_method=None)
        bootstrap = moving_block_bootstrap(work["daily_return"])
        comparison = pd.read_csv(d24_manifest.parent.parent / "2026-09-22-d23-recent-cohort-risk" / "comparison.csv")
        official = comparison.loc[comparison.candidate_id.eq(D23_OFFICIAL_ID)].iloc[0]
        summary = {
            "discovery_annualized_return": float(official.discovery_portfolio_annualized_return),
            "confirmation_annualized_return": float(official.confirmation_portfolio_annualized_return),
            "final_annualized_return": float(official.final_portfolio_annualized_return),
            "positive_trade_pnl_years": int(yearly.trade_net_pnl.gt(0).sum()),
            "positive_portfolio_years": int(yearly.portfolio_return.gt(0).sum()),
            "year_count": int(len(yearly)),
            **concentration,
            "max_industry_share_positive_pnl": float(industry.share_positive_net_pnl.max()),
            "max_stock_share_total_net_pnl": float(stocks.net_pnl.max() / concentration["total_net_pnl"]),
            "bootstrap_annualized_return_q10": float(bootstrap.annualized_return.quantile(0.10)),
            "bootstrap_annualized_return_median": float(bootstrap.annualized_return.median()),
            "bootstrap_annualized_return_q90": float(bootstrap.annualized_return.quantile(0.90)),
            "bootstrap_probability_annualized_positive": float(bootstrap.annualized_return.gt(0).mean()),
            "bootstrap_probability_annualized_gt_10pct": float(bootstrap.annualized_return.gt(0.10).mean()),
        }
        decision = evaluate_robustness(summary)
        output.mkdir(parents=True, exist_ok=True)
        yearly.to_csv(output / "yearly.csv", index=False)
        industry.to_csv(output / "industry_concentration.csv", index=False)
        stocks.to_csv(output / "stock_concentration.csv", index=False)
        bootstrap.to_csv(output / "bootstrap.csv", index=False)
        (output / "summary.json").write_text(json.dumps(_json_safe(summary), ensure_ascii=False, indent=2), encoding="utf-8")
        (output / "audit.json").write_text(json.dumps(_json_safe(decision), ensure_ascii=False, indent=2), encoding="utf-8")
        analysis = (
            "# D27 稳健性审计\n\n"
            f"- 历史稳健性门槛：{'通过' if decision['passed'] else '未通过'}\n"
            f"- 正交易净利润年份：{summary['positive_trade_pnl_years']} / {summary['year_count']}\n"
            f"- 前 10 笔盈利交易占总净利润：{summary['top_10_share_total_net_pnl']:.2%}\n"
            f"- 移除前 10 笔后剩余净利润：{summary['remaining_net_pnl_after_top_10']:.2f}\n"
            f"- bootstrap 年化 10% 分位：{summary['bootstrap_annualized_return_q10']:.2%}\n"
        )
        (output / "analysis.md").write_text(analysis, encoding="utf-8")
        outputs = ["yearly.csv", "industry_concentration.csv", "stock_concentration.csv", "bootstrap.csv", "summary.json", "audit.json", "analysis.md"]
        manifest = {
            "version": STUDY_VERSION,
            "status": "complete",
            "inputs": {
                "database": str(settings.db_path.resolve()),
                "database_version": repository.data_version(),
                "d24_manifest": str(d24_manifest.resolve()),
                "d24_manifest_sha256": _sha256(d24_manifest),
                "trades_sha256": _sha256(trades_path),
                "equity_sha256": _sha256(equity_path),
                "runtime_code_sha256": _sha256(Path(__file__)),
            },
            "frozen_parameters": {"block_size": 20, "bootstrap_samples": 1000, "seed": 20260923},
            "summary": summary,
            "audit": decision,
            "output_hashes": {name: _sha256(output / name) for name in outputs},
            "evidence_status": "retrospective robustness audit; not unseen forward evidence",
        }
        (output / "manifest.json").write_text(json.dumps(_json_safe(manifest), ensure_ascii=False, indent=2), encoding="utf-8")
        return {"summary": summary, "audit": decision, "yearly": yearly, "industry": industry, "stocks": stocks, "bootstrap": bootstrap}
    finally:
        repository.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--d24-manifest", required=True, type=Path)
    args = parser.parse_args()
    run_study(
        output=args.output,
        d24_manifest=args.d24_manifest,
        settings=QuantSettings(db_path=args.db, runs_path=args.output / "runs"),
    )


if __name__ == "__main__":
    main()
