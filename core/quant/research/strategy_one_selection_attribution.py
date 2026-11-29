"""Point-in-time attribution of the frozen D23 signal census.

This is diagnostic research, not a trading-rule optimizer: bins are descriptive
and must not be promoted to strategy rules without a separate portfolio test.
"""

from __future__ import annotations

import argparse
from datetime import date
import json
import os
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository
from core.quant.research.strategy_one_d19 import ADVANCER_Q80, MA60_Q60
from core.quant.research.strategy_one_unlimited import (
    DEFAULT_D23_MANIFEST,
    DEFAULT_OUTPUT as DEFAULT_CENSUS,
    _sha256,
    validate_frozen_inputs,
)


DEFAULT_OUTPUT = Path("research/backtests/2026-09-28-strategy-one-selection-attribution")
DEFAULT_PORTFOLIO = Path(
    "research/backtests/2026-09-22-d23-recent-cohort-risk/candidates/"
    "recent_cohort_any_loss_cap5/trades.csv"
)


def _summarize(frame: pd.DataFrame, group: str) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for label, sample in frame.groupby(group, dropna=False, observed=True, sort=True):
        returns = pd.to_numeric(sample["return_pct"], errors="coerce")
        pnl = pd.to_numeric(sample["net_pnl"], errors="coerce")
        gains = float(pnl.clip(lower=0).sum())
        losses = float(-pnl.clip(upper=0).sum())
        rows.append({
            group: str(label),
            "trades": len(sample),
            "win_rate_pct": 100.0 * float(pnl.gt(0).mean()),
            "average_return_pct": float(returns.mean()),
            "median_return_pct": float(returns.median()),
            "profit_factor": gains / losses if losses else np.nan,
            "net_pnl": float(pnl.sum()),
            "distinct_signal_days": int(sample["signal_date"].nunique()),
        })
    return pd.DataFrame(rows)


def _quantile_bucket(values: pd.Series, count: int = 4) -> pd.Series:
    numeric = pd.to_numeric(values, errors="coerce")
    valid = numeric.notna()
    result = pd.Series("missing", index=values.index, dtype="object")
    if valid.any():
        # Rank-based buckets keep tied values deterministic without dropping bins.
        result.loc[valid] = pd.qcut(
            numeric.loc[valid].rank(method="first"),
            q=count,
            labels=[f"Q{i + 1}" for i in range(count)],
        ).astype(str)
    return result


def run_study(
    *,
    output: Path = DEFAULT_OUTPUT,
    d23_manifest: Path = DEFAULT_D23_MANIFEST,
    census: Path = DEFAULT_CENSUS,
    portfolio_trades: Path = DEFAULT_PORTFOLIO,
    settings: QuantSettings | None = None,
) -> dict[str, Any]:
    settings = settings or QuantSettings.from_env()
    manifest = json.loads(d23_manifest.read_text(encoding="utf-8"))
    cache = validate_frozen_inputs(manifest, settings)
    census_manifest = json.loads((census / "manifest.json").read_text(encoding="utf-8"))
    if census_manifest["d23_manifest_sha256"] != _sha256(d23_manifest):
        raise ValueError("census and D23 manifests differ")
    trade_path = census / "trades.csv"
    if census_manifest["trades_sha256"] != _sha256(trade_path):
        raise ValueError("census trades have changed")
    unlimited = pd.read_csv(trade_path, parse_dates=["signal_date"])
    unlimited["dataset"] = "unlimited"
    portfolio = pd.read_csv(portfolio_trades, parse_dates=["signal_date"])
    portfolio["dataset"] = "portfolio"
    trades = pd.concat([unlimited, portfolio], ignore_index=True)
    trades["row_id"] = np.arange(len(trades), dtype=np.int32)
    trades["signal_date"] = trades["signal_date"].dt.date

    repository = QuantRepository(settings.db_path, read_only=True)
    try:
        if repository.data_version() != manifest["inputs"]["database_version"]:
            raise ValueError("database version differs from frozen D23 run")
        connection = repository.connection
        connection.register("census_trades", trades)
        # DuckDB on Windows cannot glob a Unicode absolute path here; cwd-relative
        # Parquet path resolves the same hashed file without materializing 11m rows.
        parquet_path = Path(os.path.relpath(cache.resolve(), Path.cwd())).as_posix()
        features = connection.execute(
            """SELECT t.row_id, c.technical_score, c.factor_score,
                      c.above_ma20_ratio, c.above_ma20_ratio_lag5,
                      c.above_ma60_ratio, c.breadth_rebound_hit,
                      i.index_code AS historical_industry,
                      TRY_CAST(json_extract_string(s.payload_json, '$.industry_excess_return_20d') AS DOUBLE)
                        AS industry_excess_return_20d,
                      TRY_CAST(json_extract_string(s.payload_json, '$.industry_excess_return_60d') AS DOUBLE)
                        AS industry_excess_return_60d,
                      TRY_CAST(json_extract_string(s.payload_json, '$.industry_above_ma20_ratio') AS DOUBLE)
                        AS industry_above_ma20_ratio,
                      TRY_CAST(json_extract_string(s.payload_json, '$.industry_amount_share_change_20d') AS DOUBLE)
                        AS industry_amount_share_change_20d
               FROM census_trades t
               LEFT JOIN read_parquet(?) c
                 ON t.ts_code = c.ts_code AND t.signal_date = c.trade_date
               LEFT JOIN raw_industry_member i
                 ON t.ts_code = i.ts_code AND t.signal_date >= i.in_date
                 AND (i.out_date IS NULL OR t.signal_date < i.out_date)
               LEFT JOIN industry_state_daily s
                 ON t.signal_date = s.trade_date AND i.index_code = s.index_code
                 AND s.feature_version = 'industry.sw_l1.v1'
               ORDER BY t.row_id""",
            [parquet_path],
        ).df()
        if len(features) != len(trades) or not features.row_id.is_unique:
            raise ValueError("feature or industry join is not one-to-one")
        if features.technical_score.isna().any():
            raise ValueError("some executed signals lack candidate features")
        frame = trades.merge(features, on="row_id", validate="one_to_one")

        start = date.fromisoformat(manifest["period"]["start"])
        end = date.fromisoformat(manifest["period"]["end"])
        market = repository.load_market_states(start, end, "market.v1")
        market = market[[
            "trade_date", "advancer_ratio", "above_ma60_ratio",
            "market_return_20d_ew", "market_return_60d_ew",
            "market_distance_ma20", "amount_ratio_5d_20d",
        ]].rename(columns={"trade_date": "signal_date", "above_ma60_ratio": "market_ma60_breadth"})
        market["signal_date"] = pd.to_datetime(market.signal_date).dt.date
        frame = frame.merge(market, on="signal_date", validate="many_to_one")
        if frame.market_ma60_breadth.isna().any():
            raise ValueError("some executed signals lack market context")

        d17 = frame.breadth_rebound_hit.fillna(False).astype(bool)
        expansion = frame.advancer_ratio.ge(ADVANCER_Q80) & frame.market_ma60_breadth.le(MA60_Q60)
        if (~(d17 | expansion)).any():
            raise ValueError("executed signal outside D23 market gate")
        frame["regime"] = np.where(d17, "breadth_rebound", "expansion_only")
        signal_year = pd.to_datetime(frame.signal_date).dt.year
        frame["period"] = np.select(
            [signal_year.le(2020), signal_year.le(2024)],
            ["2016-2020", "2021-2024"],
            default="2025-2026",
        )
        for feature in (
            "technical_score", "factor_score", "market_return_20d_ew",
            "market_return_60d_ew", "market_distance_ma20", "amount_ratio_5d_20d",
            "industry_excess_return_20d", "industry_excess_return_60d",
            "industry_above_ma20_ratio", "industry_amount_share_change_20d",
        ):
            frame[f"{feature}_quartile"] = _quantile_bucket(frame[feature])
        frame["historical_industry"] = frame.historical_industry.fillna("UNKNOWN")

        output.mkdir(parents=True, exist_ok=True)
        grouping = (
            "period", "regime", "historical_industry",
            "technical_score_quartile", "factor_score_quartile",
            "market_return_20d_ew_quartile", "market_return_60d_ew_quartile",
            "market_distance_ma20_quartile", "amount_ratio_5d_20d_quartile",
            "industry_excess_return_20d_quartile",
            "industry_excess_return_60d_quartile",
            "industry_above_ma20_ratio_quartile",
            "industry_amount_share_change_20d_quartile",
        )
        for dataset, sample in frame.groupby("dataset", sort=True):
            directory = output / dataset
            directory.mkdir(exist_ok=True)
            sample.to_csv(directory / "attributed_trades.csv", index=False)
            for group in grouping:
                _summarize(sample, group).to_csv(directory / f"by_{group}.csv", index=False)
            combined = sample.assign(period_regime=sample.period + "/" + sample.regime)
            _summarize(combined, "period_regime").to_csv(
                directory / "by_period_regime.csv", index=False
            )

        summary = {
            "version": "strategy-one-selection-attribution.v1",
            "status": "complete",
            "unlimited_trades": len(unlimited),
            "portfolio_trades": len(portfolio),
            "period": manifest["period"],
            "database_version": repository.data_version(),
            "d23_manifest_sha256": _sha256(d23_manifest),
            "census_trades_sha256": _sha256(trade_path),
            "portfolio_trades_sha256": _sha256(portfolio_trades),
            "candidate_cache_sha256": _sha256(cache),
            "unlimited_attribution_sha256": _sha256(
                output / "unlimited/attributed_trades.csv"
            ),
            "portfolio_attribution_sha256": _sha256(
                output / "portfolio/attributed_trades.csv"
            ),
            "diagnostic_only": True,
        }
        (output / "manifest.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return summary
    finally:
        repository.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    print(json.dumps(run_study(output=args.output), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
