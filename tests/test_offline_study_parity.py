import json

import pytest

from core.strategy_platform.storage import sha_file


def test_csv_compares_numeric_values_and_keeps_each_trading_date(tmp_path):
    from scripts.verify_offline_study import compare_csv, gold_tolerance

    history = tmp_path / "archive.csv"
    staged = tmp_path / "path_monthly.csv"
    history.write_text("date,unit_nav,external\n2020-01-02,1.1,5000\n2020-01-03,,0\n")
    staged.write_text("external,unit_nav,date\n5000.0,1.1000,2020-01-02\n0.0,NaN,2020-01-03\n")
    assert compare_csv(history, staged, gold_tolerance) == (2, 0)

    staged.write_text(staged.read_text().replace("2020-01-02", "2020-01-01"))
    with pytest.raises(ValueError, match="date"):
        compare_csv(history, staged, gold_tolerance)


def test_cash_tolerance_does_not_apply_to_gold_nav_or_counts():
    from scripts.verify_offline_study import compare_json, gold_tolerance

    expected = {"terminal": 1342327.557615207, "purchases": 120, "xirr": .15378058}
    rounded = dict(expected, terminal=1342327.56)
    compare_json(expected, rounded, "main_10y", gold_tolerance)
    for key, value in (("terminal", expected["terminal"] + .011), ("xirr", .15378060),
                       ("purchases", 120.000000001), ("purchases", True)):
        with pytest.raises(ValueError, match=key):
            compare_json(expected, dict(expected, **{key: value}), "main_10y", gold_tolerance)


def test_trade_order_and_missing_observations_are_preserved():
    from scripts.verify_offline_study import compare_json, index_tolerance

    trades = [{"date": "2020-01-02", "gain": None}, {"date": "2020-01-03", "gain": 0.0}]
    with pytest.raises(ValueError, match=r"trades\[0\]\.date"):
        compare_json(trades, list(reversed(trades)), "trades", index_tolerance)
    compare_json(trades, [dict(trades[0], gain=float("nan")), trades[1]], "trades", index_tolerance)
    with pytest.raises(ValueError, match="gain"):
        compare_json(trades, [dict(trades[0], gain=0.0), trades[1]], "trades", index_tolerance)


def test_archive_checksum_names_modified_file(tmp_path):
    from scripts.verify_offline_study import verify_archive

    historical = tmp_path / "旧报告.md"
    historical.write_text("v1", encoding="utf-8")
    baseline = tmp_path / "before.json"
    baseline.write_text(json.dumps({"schema": 1, "files": {historical.name: sha_file(historical)}}))
    assert verify_archive(baseline, tmp_path)["files"] == 1
    historical.write_text("v2", encoding="utf-8")
    with pytest.raises(ValueError, match="旧报告.md"):
        verify_archive(baseline, tmp_path)


def test_parameter_metadata_agrees_with_published_run_and_original_study(tmp_path):
    from scripts.verify_offline_study import check_parameters

    history = {"monthly_budget": 5000, "cash_rate": .012}
    with pytest.raises(ValueError, match="cash_rate"):
        check_parameters(tmp_path, history, dict(history, cash_rate=.02))
    (tmp_path / "manifest.json").write_text(json.dumps({"identity": {"parameters": dict(history, monthly_budget=1000)}}))
    with pytest.raises(ValueError, match="monthly_budget"):
        check_parameters(tmp_path, history, history)


def test_renamed_duplicate_input_is_detected(tmp_path):
    from scripts.verify_offline_study import check_no_input_copies

    original = tmp_path / "original.csv"
    original.write_bytes(b"12345")
    output = tmp_path / "output"
    output.mkdir()
    renamed = output / "renamed.txt"
    renamed.write_bytes(b"54321")
    fingerprints = {5: {sha_file(original)}}
    check_no_input_copies(output, fingerprints)
    renamed.write_bytes(original.read_bytes())
    with pytest.raises(ValueError, match="renamed.txt"):
        check_no_input_copies(output, fingerprints)
