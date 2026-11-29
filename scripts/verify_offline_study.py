"""Read-only migration checks against the original November 2026 studies.

Run from the repository root: python -m scripts.verify_offline_study
{gold,index-exits,dividend-baseline} <run-directory>, or archive <pre-migration-checksum-file>.
"""
import argparse
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
from pandas.api.types import is_bool_dtype, is_integer_dtype, is_numeric_dtype

from core.strategy_platform.storage import read_json, sha_file

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "投资管理与规划" / "研究"
GOLD = RESEARCH / "黄金周月定投-2026-11-18"
INDEX = RESEARCH / "卖出机制对比-2026-11-23"
UPSTREAM = RESEARCH / "递增分批与资金节流-2026-11-22"
DIVIDEND_ARCHIVE = ROOT / "data/research_runs/红利30股实测-2026-11-24/2026-11-26-baseline-monthly-v1"
# Fixed migration baselines from the original simulations; changing ongoing study
# defaults must not also change the independent reference used to check history.
GOLD_PARAMETERS = {
    "monthly_budget": 5000, "monthly_day": 1, "weekday": 2, "arrival_day": "end",
    "cash_rate": .012, "main_fee": 0, "main_minimum_fee": 0, "main_lot": 0,
    "main_first": "2016-10", "main_months": 120, "long_first": "2015-01", "long_months": 141,
    "rolling_months": [60, 120], "rolling_last": "2026-09",
    "calendar_month_days": [1, 8, 15, 22], "calendar_weekdays": [0, 1, 2, 3, 4],
    "price_first": "2016-06", "price_months": 122, "price_fee": .0003,
    "price_minimum_fees": [0, 5], "price_lot": 100, "bonus_first": "2015-01",
    "bonus_last": "2025-10", "bonus_months": 12, "bonus_budget": 223290,
    "bonus_release_months": 3, "trading_days_per_year": 244, "days_per_year": 365.25, "seed": None,
}
INDEX_ACCOUNT = {"initial_cny": 100000, "cash_rate": .012, "one_way_cost": .002,
                 "external_flows": 0, "signal_delay_sessions": 1, "verification_seed": 23}


def gold_tolerance(key):
    if key in {"principal", "external", "external_total"}:
        return 0.0
    if key in {"terminal", "gain", "end_cash", "terminal_diff", "monthly_terminal", "weekly_terminal"}:
        return 0.01
    return 1e-8


def index_tolerance(key):
    # The independent historical ledger reconciled CNY amounts to 1e-5.
    if key in {"cash", "wealth", "terminal", "profit", "gross", "fee", "fees", "cost_basis",
               "cycle_base", "basis_after", "basis_before", "basis_removed", "cumulative_buy",
               "realized_profit", "realized_stock_profit", "unrealized_stock_profit", "cash_interest",
               "end_cash", "equity_gross_profit", "spent", "received", "remaining_market",
               "stock_profit", "min_terminal_profit", "account_max_profit", "profit_at_pe_max",
               "profit_at_rank_max"}:
        return 1e-5
    return 1e-8


def _mismatch(where, expected, actual):
    raise ValueError(f"{where}: expected {expected!r}, found {actual!r}")


def _same_keys(where, expected, actual):
    missing = expected - actual
    extra = actual - expected
    if missing or extra:
        raise ValueError(f"{where}: missing {sorted(missing)}, unexpected {sorted(extra)}")


def compare_json(expected, actual, where, tolerance, key=""):
    """Check the archive's structure, ordered lists and values; return max absolute difference."""
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            _mismatch(where, "object", type(actual).__name__)
        _same_keys(where, expected.keys(), actual.keys())
        return max((compare_json(value, actual[k], f"{where}.{k}", tolerance, k)
                    for k, value in expected.items()), default=0.0)
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(expected) != len(actual):
            _mismatch(where, f"list of {len(expected)}", len(actual) if isinstance(actual, list) else actual)
        return max((compare_json(left, right, f"{where}[{i}]", tolerance, key)
                    for i, (left, right) in enumerate(zip(expected, actual))), default=0.0)
    if expected is None or isinstance(expected, float) and math.isnan(expected):
        if actual is None or isinstance(actual, float) and math.isnan(actual):
            return 0.0
    elif type(expected) in (int, float) and type(actual) in (int, float):
        delta = abs(expected - actual)
        if delta <= (0.0 if isinstance(expected, int) else tolerance(key)):
            return delta
    elif type(actual) is type(expected) and actual == expected:
        return 0.0
    _mismatch(where, expected, actual)


def compare_csv(reference, candidate, tolerance):
    """Compare by column name and row position with strict dates, IDs and missing values."""
    left = pd.read_csv(reference, float_precision="round_trip")
    right = pd.read_csv(candidate, float_precision="round_trip")
    name = str(candidate)
    _same_keys(name, set(left.columns), set(right.columns))
    if len(left) != len(right):
        _mismatch(name, f"{len(left)} rows", f"{len(right)} rows")
    largest = 0.0
    for key, expected in left.items():
        actual = right[key]
        if is_numeric_dtype(expected) and not is_bool_dtype(expected):
            if not is_numeric_dtype(actual) or is_bool_dtype(actual):
                _mismatch(f"{name}.{key}", "numeric column", actual.dtype)
            a = expected.to_numpy(dtype=float)
            b = actual.to_numpy(dtype=float)
            finite = np.isfinite(a) & np.isfinite(b)
            limit = 0.0 if is_integer_dtype(expected) else tolerance(key)
            match = np.isclose(a, b, atol=limit, rtol=0, equal_nan=True)
            largest = max(largest, np.abs(a[finite] - b[finite]).max(initial=0.0))
        else:
            # Treat text and boolean identifiers exactly; compare paired nulls explicitly.
            match = ((expected.isna() & actual.isna()) |
                     expected.astype("string").eq(actual.astype("string")).fillna(False)).to_numpy(dtype=bool)
        if not match.all():
            pos = int(np.flatnonzero(~match)[0])
            _mismatch(f"{name} row {pos + 1}.{key}", expected.iloc[pos], actual.iloc[pos])
    return len(left), float(largest)


def check_parameters(directory, expected, reported):
    """Validate the effective scenario and, after publication, the recorded identity."""
    exact = lambda key: 0.0
    compare_json(expected, {k: reported[k] for k in expected}, "results.json.parameters", exact)
    manifest = directory / "manifest.json"
    if manifest.is_file():
        identity = read_json(manifest)["identity"]["parameters"]
        compare_json(reported, identity, "manifest.json.identity.parameters", exact)


def check_no_input_copies(directory, fingerprints):
    for path in directory.rglob("*"):
        if path.is_file():
            hashes = fingerprints.get(path.stat().st_size)
            if hashes and sha_file(path) in hashes:
                raise ValueError(f"Run contains a duplicate of a frozen input: {path.relative_to(directory)}")


def verify_gold(directory):
    original = read_json(GOLD / "results.json")
    result = read_json(directory / "results.json")
    if directory.resolve() != GOLD:
        check_parameters(directory, GOLD_PARAMETERS, result["parameters"])
    historical_hashes = {k.replace("\\", "/"): v for k, v in original["audit"]["hashes"].items()}
    for record in (original, result):
        hashes = record["audit"]["hashes"]
        record["audit"]["hashes"] = {k.replace("\\", "/"): v for k, v in hashes.items()}
    for name, checksum in historical_hashes.items():
        if sha_file(RESEARCH / name) != checksum:
            _mismatch(name, checksum, "changed input")
    # New provenance/parameter fields may accompany the preserved historical results.
    result = {k: result[k] for k in original}
    result["audit"] = {k: result["audit"][k] for k in original["audit"]}
    result_error = compare_json(original, result, "results.json", gold_tolerance)
    if len(historical_hashes) != 3 or result["checks"]["flat_price_control"] != "passed":
        raise ValueError("Gold migration requires the three frozen inputs and a passed flat-price control")
    paths = {}
    path_error = 0.0
    for name in ("path_monthly.csv", "path_weekly.csv"):
        count, error = compare_csv(GOLD / name, directory / name, gold_tolerance)
        paths[name] = count
        path_error = max(path_error, error)
    rolling_rows, rolling_error = compare_csv(GOLD / "rolling_windows.csv",
                                              directory / "rolling_windows.csv", gold_tolerance)
    return {"input_hashes": len(historical_hashes), "daily_rows": paths, "rolling_windows": rolling_rows,
            "main_10y": [{k: row[k] for k in ("frequency", "principal", "terminal", "purchases", "xirr",
                                               "max_drawdown")} for row in result["main_10y"]],
            "flat_price_control": "passed", "max_abs_result_difference": result_error,
            "max_abs_daily_difference": path_error, "max_abs_rolling_difference": rolling_error}


def _index_inputs(directory):
    manifest = "data_manifest.json"
    original = read_json(INDEX / manifest)
    groups = read_json(directory / manifest)
    compare_json(original, read_json(UPSTREAM / manifest), "upstream data_manifest.json", index_tolerance)
    if len(groups) != 8 or len(original) != 8 or (directory / "inputs").exists():
        raise ValueError("Index migration requires eight upstream input references with no local inputs directory")
    fingerprints = {}
    for i, (archived, row) in enumerate(zip(original, groups)):
        compare_json(archived, {k: row[k] for k in archived}, f"data_manifest[{i}]", index_tolerance)
        name = archived["group"] + ".csv"
        source = UPSTREAM / "inputs" / name
        if Path(row["source_path"]).as_posix() != source.relative_to(ROOT).as_posix():
            _mismatch(f"{manifest}[{i}].source_path", source.relative_to(ROOT).as_posix(), row["source_path"])
        for path in (source, INDEX / "inputs" / name):
            checksum = sha_file(path)
            if checksum != archived["sha256"]:
                _mismatch(path, archived["sha256"], checksum)
        fingerprints.setdefault(source.stat().st_size, set()).add(archived["sha256"])
    check_no_input_copies(directory, fingerprints)
    return len(groups)


def verify_index(directory):
    count = _index_inputs(directory)
    manifest = directory / "manifest.json"
    if manifest.is_file():
        params = read_json(manifest)["identity"]["parameters"]
        compare_json(INDEX_ACCOUNT, {k: params[k] for k in INDEX_ACCOUNT},
                     "manifest.json.identity.parameters", lambda key: 0.0)
    checks = read_json(directory / "verification.json")
    original_checks = read_json(INDEX / "verification.json")
    required = {"passed": True, "input_hashes": 8, "paths": 244, "trade_records": 3475,
                "old_pe_equivalence_cases": 16, "batch_scalar_cases": 16, "checks": original_checks["checks"]}
    compare_json(required, {k: checks[k] for k in required}, "verification.json", index_tolerance)
    if not 0 <= checks["ledger_max_error_cny"] < 1e-5:
        raise ValueError(f"Independent replay exceeded the CNY tolerance: {checks['ledger_max_error_cny']}")

    details = read_json(INDEX / "details.json")
    detail_error = compare_json(details, read_json(directory / "details.json"), "details.json", index_tolerance)
    if len(details) != 244:
        _mismatch("details.json", 244, len(details))
    for folder, suffix in (("paths", ".csv"), ("trades", ".json")):
        expected = {tag + suffix for tag in details}
        for base in (INDEX, directory):
            _same_keys(str(base / folder), expected, {p.name for p in (base / folder).glob("*" + suffix)})
    trade_count = daily_rows = 0
    trade_error = daily_error = 0.0
    for tag in details:
        trade_file = Path("trades") / f"{tag}.json"
        trades = read_json(directory / trade_file)
        trade_error = max(trade_error, compare_json(read_json(INDEX / trade_file), trades,
                                                    str(trade_file), index_tolerance))
        trade_count += len(trades)
        path = Path("paths") / f"{tag}.csv"
        rows, error = compare_csv(INDEX / path, directory / path, index_tolerance)
        daily_rows += rows
        daily_error = max(daily_error, error)
    if trade_count != 3475:
        _mismatch("trades", 3475, trade_count)

    table_rows = {}
    table_error = 0.0
    tables = sorted(INDEX.glob("*.csv")) + sorted((INDEX / "grids").glob("*.csv"))
    for archive in tables:
        relative = archive.relative_to(INDEX)
        rows, error = compare_csv(archive, directory / relative, index_tolerance)
        table_rows[relative.as_posix()] = rows
        table_error = max(table_error, error)
    return {"input_hashes": count, "input_copies": 0, "paths": len(details), "daily_rows": daily_rows,
            "trade_records": trade_count, "old_pe_equivalence_cases": checks["old_pe_equivalence_cases"],
            "batch_scalar_cases": checks["batch_scalar_cases"], "ledger_max_error_cny": checks["ledger_max_error_cny"],
            "table_rows": table_rows, "max_abs_details_difference": detail_error,
            "max_abs_trade_difference": trade_error, "max_abs_daily_difference": daily_error,
            "max_abs_table_difference": table_error}


def verify_dividend(directory):
    tables = ("逐窗.csv", "汇总.csv", "基线分项.csv")
    comparisons = {name: compare_csv(DIVIDEND_ARCHIVE / name, directory / name, lambda _: 1e-8)
                   for name in tables}
    name = "逐笔.parquet"
    archived_trades = pd.read_parquet(DIVIDEND_ARCHIVE / name)
    replayed_trades = pd.read_parquet(directory / name)
    try:
        pd.testing.assert_frame_equal(archived_trades, replayed_trades, check_exact=True)
    except AssertionError as error:
        raise ValueError(f"{name} 与原成交记录不符：{error}") from error
    comparisons[name] = (len(archived_trades), 0.0)
    checks = read_json(directory / "verification.json")
    historical = read_json(DIVIDEND_ARCHIVE / "manifest.json")
    for key in ("accounts", "prior_reproduced"):
        if checks[key] != historical[key]:
            _mismatch(f"verification.json.{key}", historical[key], checks[key])
    return {"table_rows": {key: value[0] for key, value in comparisons.items()},
            "max_abs_table_difference": max(value[1] for value in comparisons.values())}


VERIFIERS = {"gold": verify_gold, "index-exits": verify_index, "dividend-baseline": verify_dividend}


def verify_study(study, directory):
    verify = VERIFIERS[study]
    return {"study": study, "passed": True, **verify(Path(directory))}


def verify_archive(baseline, root=ROOT):
    record = read_json(baseline)
    if record["schema"] != 1 or not record["files"]:
        raise ValueError("Expected a populated pre-migration SHA-256 baseline")
    for name, expected in record["files"].items():
        actual = sha_file(root / name)
        if expected != actual:
            _mismatch(name, expected, actual)
    return {"passed": True, "files": len(record["files"]), "baseline_sha256": sha_file(baseline)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", choices=(*VERIFIERS, "archive"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    try:
        result = verify_archive(args.path) if args.study == "archive" else verify_study(args.study, args.path)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Migration check failed: {error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
