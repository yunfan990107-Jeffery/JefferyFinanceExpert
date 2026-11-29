"""Point-in-time feature and target construction for the D6 factor census."""
from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from core.quant.research.factor_census_statistics import leave_one_out_excess


def _number(frame: pd.DataFrame, column: str) -> pd.Series:
    if column not in frame:
        return pd.Series(np.nan, index=frame.index, dtype=float)
    return pd.to_numeric(frame[column], errors="coerce").astype(float)


def _safe_ratio(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
    return numerator / denominator.replace(0.0, np.nan)


def slot_returns(labels: pd.DataFrame) -> pd.Series:
    required = {"status", "entered", "net_return_pct"}
    missing = required.difference(labels.columns)
    if missing:
        raise ValueError(f"missing label columns: {sorted(missing)}")
    status = labels["status"].astype("string")
    entered = labels["entered"].fillna(False).astype(bool)
    net = pd.to_numeric(labels["net_return_pct"], errors="coerce")
    result = pd.Series(0.0, index=labels.index, dtype=float, name="slot_return")
    result.loc[status.eq("closed")] = net.loc[status.eq("closed")]
    result.loc[entered & ~status.eq("closed")] = -100.0
    return result


def compute_universal_features(bars: pd.DataFrame) -> pd.DataFrame:
    """Compute primitive features for one stock using current/past rows only."""
    required = {
        "trade_date", "open", "high", "low", "close", "pre_close",
        "continuous_close", "volume_shares", "amount_yuan",
    }
    missing = required.difference(bars.columns)
    if missing:
        raise ValueError(f"missing feature columns: {sorted(missing)}")
    if "ts_code" in bars and bars["ts_code"].nunique(dropna=False) > 1:
        raise ValueError("universal features require exactly one stock")
    work = bars.sort_values("trade_date", kind="stable").copy()
    adjusted = _number(work, "continuous_close")
    volume = _number(work, "volume_shares")
    amount = _number(work, "amount_yuan")
    turnover = _number(work, "turnover_rate_f")
    raw_open = _number(work, "open")
    raw_high = _number(work, "high")
    raw_low = _number(work, "low")
    raw_close = _number(work, "close")
    pre_close = _number(work, "pre_close")

    daily_decimal = adjusted.pct_change(fill_method=None)
    daily_pct = daily_decimal * 100.0
    output = pd.DataFrame(index=work.index)
    output["return_1"] = daily_pct
    for window in (3, 5, 10, 20, 60):
        output[f"return_{window}"] = adjusted.pct_change(window, fill_method=None) * 100.0

    moving = {}
    for window in (5, 20, 60):
        moving[window] = adjusted.rolling(window, min_periods=window).mean()
        output[f"distance_ma{window}"] = (_safe_ratio(adjusted, moving[window]) - 1.0) * 100.0
    for window in (5, 20):
        output[f"ma{window}_slope_5"] = (
            _safe_ratio(moving[window], moving[window].shift(5)) - 1.0
        ) * 100.0

    for window in (20, 60):
        low = adjusted.rolling(window, min_periods=window).min()
        high = adjusted.rolling(window, min_periods=window).max()
        output[f"position_{window}"] = _safe_ratio(adjusted - low, high - low)
        output[f"distance_high_{window}"] = (_safe_ratio(adjusted, high) - 1.0) * 100.0

    prior_five_volume = volume.shift(1).rolling(5, min_periods=5).mean()
    volume20 = volume.rolling(20, min_periods=20).mean()
    amount20 = amount.rolling(20, min_periods=20).mean()
    turnover20 = turnover.rolling(20, min_periods=20).mean()
    output["volume_vs_prior5"] = _safe_ratio(volume, prior_five_volume)
    output["volume_vs20"] = _safe_ratio(volume, volume20)
    output["amount_vs20"] = _safe_ratio(amount, amount20)
    output["turnover_rate_f"] = turnover
    output["turnover_vs20"] = _safe_ratio(turnover, turnover20)
    up_volume = volume.where(daily_decimal > 0, 0.0)
    down_volume = volume.where(daily_decimal < 0, 0.0)
    for window in (10, 20):
        output[f"up_down_volume_{window}"] = _safe_ratio(
            up_volume.rolling(window, min_periods=window).sum(),
            down_volume.rolling(window, min_periods=window).sum(),
        )
    output["positive_volume_share_20"] = _safe_ratio(
        up_volume.rolling(20, min_periods=20).sum(),
        volume.rolling(20, min_periods=20).sum(),
    )
    output["volume_contraction_5_20"] = _safe_ratio(
        volume.rolling(5, min_periods=5).mean(),
        volume.shift(5).rolling(15, min_periods=15).mean(),
    )

    candle_range = raw_high - raw_low
    output["range_pct"] = _safe_ratio(candle_range, pre_close) * 100.0
    output["gap_pct"] = (_safe_ratio(raw_open, pre_close) - 1.0) * 100.0
    output["body_pct"] = _safe_ratio(raw_close - raw_open, pre_close) * 100.0
    upper_anchor = pd.concat([raw_open, raw_close], axis=1).max(axis=1)
    lower_anchor = pd.concat([raw_open, raw_close], axis=1).min(axis=1)
    output["upper_shadow_ratio"] = _safe_ratio(raw_high - upper_anchor, candle_range)
    output["lower_shadow_ratio"] = _safe_ratio(lower_anchor - raw_low, candle_range)
    output["close_location"] = _safe_ratio(raw_close - raw_low, candle_range)

    output["volatility_20"] = daily_pct.rolling(20, min_periods=20).std()
    downside_squared = daily_pct.clip(upper=0.0).pow(2)
    output["downside_volatility_20"] = np.sqrt(
        downside_squared.rolling(20, min_periods=20).mean()
    )
    output["amihud_20"] = _safe_ratio(daily_pct.abs(), amount).rolling(
        20, min_periods=20
    ).mean()

    limit_up = _number(work, "limit_status").eq(1)
    output["limit_up_10"] = limit_up.shift(1).rolling(10, min_periods=1).sum()
    positions = pd.Series(np.arange(len(work), dtype=float), index=work.index)
    previous_limit_position = positions.where(limit_up).shift(1).ffill()
    days_since = positions - previous_limit_position
    output["days_since_limit_up"] = days_since.where(days_since.le(60))
    s1 = (
        daily_pct.le(-3.0)
        & raw_close.lt(raw_open)
        & volume.ge(prior_five_volume * 1.5)
    )
    output["s1_count_10"] = s1.shift(1).rolling(10, min_periods=1).sum()
    output["log_total_mv"] = np.log(_number(work, "total_mv").where(lambda x: x > 0))
    output["log_liquidity"] = np.log(amount20.where(amount20 > 0))
    return output.replace([np.inf, -np.inf], np.nan)


def compute_feature_batch(bars: pd.DataFrame) -> pd.DataFrame:
    """Compute universal features independently for each stock in a batch."""
    required = {"ts_code", "trade_date"}
    missing = required.difference(bars.columns)
    if missing:
        raise ValueError(f"missing batch columns: {sorted(missing)}")
    frames: list[pd.DataFrame] = []
    for code, stock in bars.groupby("ts_code", sort=True):
        ordered = stock.sort_values("trade_date", kind="stable").reset_index(drop=True)
        features = compute_universal_features(ordered).reset_index(drop=True)
        key_columns = ["ts_code", "trade_date"]
        if "total_mv" in ordered:
            key_columns.append("total_mv")
        keys = ordered.loc[:, key_columns].reset_index(drop=True)
        frames.append(pd.concat([keys, features], axis=1))
    if not frames:
        return pd.DataFrame(columns=["ts_code", "trade_date"])
    result = pd.concat(frames, ignore_index=True)
    result["trade_date"] = pd.to_datetime(result["trade_date"])
    if result[["ts_code", "trade_date"]].duplicated().any():
        raise ValueError("feature batch must be unique by stock and date")
    return result


_B1_FEATURE_MAP = {
    "j_value": "j_value",
    "max_volume_ratio_30d_in_5d": "recent_volume_spike",
    "signal_volume_ratio_vs_prior_5": "signal_volume_ratio",
    "impulse_gain_pct": "impulse_gain_pct",
    "up_down_volume_ratio": "wave_up_down_volume_ratio",
    "retracement_ratio": "retracement_ratio",
    "pullback_volume_ratio": "pullback_volume_ratio",
}
_BRICK_FEATURE_MAP = {
    "brick_value": "brick_value",
    "strength": "brick_strength",
}


def _normalise_feature_source(
    frame: pd.DataFrame | None,
    mapping: dict[str, str],
) -> pd.DataFrame | None:
    if frame is None:
        return None
    required = {"ts_code", "trade_date"}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"missing feature source keys: {sorted(missing)}")
    columns = ["ts_code", "trade_date", *[name for name in mapping if name in frame]]
    result = frame.loc[:, columns].rename(columns=mapping).copy()
    result["trade_date"] = pd.to_datetime(result["trade_date"])
    if result[["ts_code", "trade_date"]].duplicated().any():
        raise ValueError("feature source must be unique by stock and date")
    return result


def merge_research_features(
    base: pd.DataFrame,
    *,
    b1: pd.DataFrame | None = None,
    brick: pd.DataFrame | None = None,
    industry: pd.DataFrame | None = None,
) -> pd.DataFrame:
    required = {"ts_code", "trade_date", "industry"}
    missing = required.difference(base.columns)
    if missing:
        raise ValueError(f"missing base feature columns: {sorted(missing)}")
    result = base.copy()
    result["trade_date"] = pd.to_datetime(result["trade_date"])
    if result[["ts_code", "trade_date"]].duplicated().any():
        raise ValueError("base panel must be unique by stock and date")
    for source, mapping in ((b1, _B1_FEATURE_MAP), (brick, _BRICK_FEATURE_MAP)):
        normalised = _normalise_feature_source(source, mapping)
        if normalised is not None:
            result = result.merge(
                normalised,
                on=["ts_code", "trade_date"],
                how="left",
                validate="one_to_one",
            )
    if industry is not None:
        required_industry = {"trade_date", "index_code"}
        missing_industry = required_industry.difference(industry.columns)
        if missing_industry:
            raise ValueError(f"missing industry source keys: {sorted(missing_industry)}")
        context = industry.copy()
        context["trade_date"] = pd.to_datetime(context["trade_date"])
        if context[["trade_date", "index_code"]].duplicated().any():
            raise ValueError("industry source must be unique by date and industry")
        result = result.merge(
            context,
            left_on=["trade_date", "industry"],
            right_on=["trade_date", "index_code"],
            how="left",
            validate="many_to_one",
        ).drop(columns=["index_code"])
    return result


def _date_tercile(frame: pd.DataFrame, column: str) -> pd.Series:
    values = pd.to_numeric(frame[column], errors="coerce")
    ranks = values.groupby(pd.to_datetime(frame["trade_date"])).rank(
        pct=True,
        method="average",
    )
    return pd.Series(np.ceil(ranks * 3).clip(1, 3), index=frame.index, dtype="Int64")


def attach_neutral_targets(frame: pd.DataFrame) -> pd.DataFrame:
    required = {"trade_date", "industry", "total_mv", "liquidity", "slot_return"}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"missing target columns: {sorted(missing)}")
    result = frame.copy()
    result["trade_date"] = pd.to_datetime(result["trade_date"])
    result["size_tercile"] = _date_tercile(result, "total_mv")
    result["liquidity_tercile"] = _date_tercile(result, "liquidity")
    result["market_excess"] = leave_one_out_excess(
        result,
        outcome="slot_return",
        groups=["trade_date"],
    )
    result["industry_excess"] = leave_one_out_excess(
        result,
        outcome="slot_return",
        groups=["trade_date", "industry"],
    )
    result["strict_excess"] = leave_one_out_excess(
        result,
        outcome="slot_return",
        groups=["trade_date", "industry", "size_tercile", "liquidity_tercile"],
    )
    missing_industry = result["industry"].isna() | result["industry"].astype(str).eq("")
    result.loc[missing_industry, ["industry_excess", "strict_excess"]] = np.nan
    return result


_INDUSTRY_CONTEXT_COLUMNS = (
    "industry_excess_return_5d",
    "industry_excess_return_20d",
    "positive_excess_days_10d",
    "top_quintile_rank_days_10d",
    "industry_above_ma20_ratio",
    "industry_amount_share_change_20d",
)
_INDUSTRY_RENAME = {
    "positive_excess_days_10d": "industry_positive_excess_days_10d",
    "top_quintile_rank_days_10d": "industry_top_quintile_days_10d",
}


def _sql_path(path: str | Path) -> str:
    return str(path).replace("\\", "/").replace("'", "''")


def _load_label_year(connection, label_glob: str | Path, year: int) -> pd.DataFrame:
    path = _sql_path(label_glob)
    frame = connection.execute(
        f"""
        SELECT ts_code, signal_date, status, entered, net_return_pct,
               period, industry, liquidity, event_id
        FROM read_parquet('{path}')
        WHERE year(signal_date) = ? AND period <> 'purged'
        ORDER BY ts_code, signal_date
        """,
        [int(year)],
    ).df()
    if frame.empty:
        return frame
    frame = frame.rename(columns={"signal_date": "trade_date"})
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    if frame[["ts_code", "trade_date"]].duplicated().any():
        raise ValueError("D0 labels must be unique by stock and date")
    frame["slot_return"] = slot_returns(frame)
    frame["complete_return"] = pd.to_numeric(
        frame["net_return_pct"], errors="coerce"
    ).where(frame["status"].eq("closed"))
    return frame


def _load_cache_year(
    path: str | Path | None,
    *,
    year: int,
    columns: list[str],
) -> pd.DataFrame | None:
    if path is None:
        return None
    start = date(year, 1, 1)
    stop = date(year + 1, 1, 1)
    return pd.read_parquet(
        Path(path),
        columns=columns,
        filters=[("trade_date", ">=", start), ("trade_date", "<", stop)],
    )


def _load_industry_context(connection, year: int) -> pd.DataFrame:
    rows = connection.execute(
        """
        SELECT trade_date, index_code, payload_json
        FROM industry_state_daily
        WHERE feature_version='industry.sw_l1.v1' AND year(trade_date)=?
        ORDER BY trade_date, index_code
        """,
        [int(year)],
    ).df()
    if rows.empty:
        return pd.DataFrame(columns=["trade_date", "index_code", *_INDUSTRY_CONTEXT_COLUMNS])
    payloads = pd.DataFrame(
        [json.loads(value) if value else {} for value in rows.pop("payload_json")],
        index=rows.index,
    )
    result = pd.concat([rows, payloads.reindex(columns=_INDUSTRY_CONTEXT_COLUMNS)], axis=1)
    return result.rename(columns=_INDUSTRY_RENAME)


def _enrich_daily_basic(connection, bars: pd.DataFrame, codes: list[str]) -> pd.DataFrame:
    if {"turnover_rate_f", "total_mv"}.issubset(bars.columns):
        return bars
    placeholders = ", ".join("?" for _ in codes)
    start = pd.to_datetime(bars.trade_date).min().date()
    end = pd.to_datetime(bars.trade_date).max().date()
    basic = connection.execute(
        "SELECT ts_code, trade_date, turnover_rate_f, total_mv "
        "FROM raw_daily_basic WHERE trade_date BETWEEN ? AND ? "
        f"AND ts_code IN ({placeholders})",
        [start, end, *codes],
    ).df()
    basic["trade_date"] = pd.to_datetime(basic["trade_date"])
    result = bars.copy()
    result["trade_date"] = pd.to_datetime(result["trade_date"])
    return result.merge(
        basic,
        on=["ts_code", "trade_date"],
        how="left",
        validate="one_to_one",
    )


def build_year_panel(
    repository,
    *,
    label_glob: str | Path,
    year: int,
    b1_path: str | Path | None = None,
    brick_path: str | Path | None = None,
    batch_size: int = 250,
) -> pd.DataFrame:
    """Build one resumable D6 year from D0 labels and point-in-time features."""
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    labels = _load_label_year(repository.connection, label_glob, year)
    if labels.empty:
        return labels
    codes = sorted(labels.ts_code.unique())
    end = labels.trade_date.max().date()
    warmup_start = date(year, 1, 1) - timedelta(days=240)
    feature_frames: list[pd.DataFrame] = []
    label_keys = labels.loc[:, ["ts_code", "trade_date"]]
    for offset in range(0, len(codes), batch_size):
        batch_codes = codes[offset:offset + batch_size]
        bars = repository.load_standard_bars(warmup_start, end, batch_codes)
        if bars.empty:
            continue
        bars = _enrich_daily_basic(repository.connection, bars, batch_codes)
        features = compute_feature_batch(bars)
        wanted = label_keys.loc[label_keys.ts_code.isin(batch_codes)]
        feature_frames.append(
            features.merge(
                wanted,
                on=["ts_code", "trade_date"],
                how="inner",
                validate="one_to_one",
            )
        )
    if not feature_frames:
        raise ValueError(f"no feature rows built for {year}")
    universal = pd.concat(feature_frames, ignore_index=True)
    panel = labels.merge(
        universal,
        on=["ts_code", "trade_date"],
        how="left",
        validate="one_to_one",
    )
    b1 = _load_cache_year(
        b1_path,
        year=year,
        columns=["ts_code", "trade_date", *_B1_FEATURE_MAP],
    )
    brick = _load_cache_year(
        brick_path,
        year=year,
        columns=["ts_code", "trade_date", *_BRICK_FEATURE_MAP],
    )
    industry = _load_industry_context(repository.connection, year)
    panel = merge_research_features(panel, b1=b1, brick=brick, industry=industry)
    panel = attach_neutral_targets(panel)
    if len(panel) != len(labels) or panel[["ts_code", "trade_date"]].duplicated().any():
        raise AssertionError("year panel changed the D0 event cardinality")
    return panel.sort_values(["trade_date", "ts_code"], kind="stable").reset_index(drop=True)
