"""Verified sources for the long-term portfolio research page."""
from datetime import date
import hashlib
import json
from math import fsum, isclose, isfinite
from pathlib import Path
import re

from core.strategy_platform.storage import read_json, write_json


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "投资管理与规划/研究/五年十年资金链测算/逐年起点复算"
OUTPUT_ROOT = ROOT / "data/research_runs"
KEY = "portfolio-full"
RESULT = "全组合对照结果.json"
ARCHIVE = SOURCE / RESULT
# Text hash for the confirmed 2026-11-08 archive across LF/CRLF checkouts.
ARCHIVE_SHA256 = "ab5bce7b8d2d16ba9b9c45f4390604dafbb158ad1511e84b98d6a1a23d1d36f7"
SELECTION = "published.json"
PRIMARY = "按缺口补仓"
MIXED = {PRIMARY, "仅新增非A股", "固定比例入金"}
MODELS = MIXED | {"全纳指", "全标普", "全美股红利", "长电工行各半", "全长江电力", "全工商银行"}


def validate_comparison(bundle):
    """Check the historical page contract and cash identities before selection."""
    windows = bundle["windows"]
    spans = {"固定5年": [(y, y + 5) for y in range(2010, 2022)],
             "固定10年": [(y, y + 10) for y in range(2010, 2017)],
             "到2026年": [(y, 2026) for y in range(2010, 2026)]}
    seen = {}
    scenarios = 0
    for label, periods in spans.items():
        rows = windows[label]
        if len(rows) != len(periods):
            raise ValueError(f"{label} 窗口数量不符")
        for row, period in zip(rows, periods):
            start, end = (date.fromisoformat(row[key]) for key in ("start", "end"))
            if (start.year, end.year) != period or start.month != 7 or end.month != 7:
                raise ValueError(f"{label} 的起止日期不符")
            if period in seen:
                if row != seen[period]:
                    raise ValueError(f"{period} 在重叠窗口中的数据不一致")
                continue
            seen[period] = row
            if set(row["model"]) != MODELS or set(row["archive"]) != (MIXED if start.year >= 2016 else set()):
                raise ValueError(f"{period} 缺少对照策略或 D23 归档")
            baseline = row["model"][PRIMARY]["principal"]
            for item in (*row["model"].values(), *row["archive"].values()):
                scenarios += 1
                if not all(isfinite(item[k]) for k in ("mwr", "twr", "mdd", "sharpe")):
                    raise ValueError(f"{period} 风险收益指标无效")
                paid = fsum(item[k] for k in ("initial", "salary", "bonus"))
                pairs = ((item["principal"], baseline), (paid, baseline),
                         (item["wealth"] - baseline, item["gain"]),
                         (fsum(item["contribution"].values()), item["gain"]))
                if not all(isclose(a, b, abs_tol=1e-5, rel_tol=0) for a, b in pairs):
                    raise ValueError(f"{period} 本金、期末资产或归因无法勾稽")
                if period in ((2010, 2026), (2016, 2026)):
                    path = item["path"]
                    count = (end.year - start.year) * 12 + 1
                    if (any(len(path[k]) != count for k in ("date", "nav", "wealth"))
                            or path["date"][0] != row["start"] or path["date"][-1] != row["end"]
                            or not isclose(path["wealth"][-1], item["wealth"], abs_tol=1e-5, rel_tol=0)):
                        raise ValueError(f"{period} 月末路径不完整")
    return {"passed": True, "windows": len(seen), "scenarios": scenarios}


def _location(output_root, run_id):
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{64}", run_id):
        raise ValueError("运行 ID 须为清单中的 64 位小写哈希")
    return output_root / SOURCE.name / run_id / RESULT


def _read_source(path, expected, *, archive=False):
    raw = path.read_bytes()
    content = raw.replace(b"\r\n", b"\n") if archive else raw
    if hashlib.sha256(content).hexdigest() != expected:
        raise ValueError(f"全组合结果校验失败：{path}")
    return json.loads(raw)


def source_for_run(output_root, run_id):
    """Resolve an explicitly named comparison, without following the page selector."""
    if run_id == "archive":
        return ARCHIVE, ARCHIVE_SHA256
    from core.research_runs import inspect_stored_run

    path = _location(output_root, run_id)
    manifest = inspect_stored_run(path.parent)
    if manifest["identity"]["study"] != KEY or RESULT not in manifest["artifacts"]:
        raise ValueError("此版本不是全组合对照运行")
    return path, manifest["artifacts"][RESULT]["sha256"]


def verified_source(output_root, run_id):
    path, checksum = source_for_run(output_root, run_id)
    bundle = _read_source(path, checksum, archive=run_id == "archive")
    validate_comparison(bundle)
    return path, checksum, bundle


def publish(output_root, run_id):
    _, checksum, _ = verified_source(output_root, run_id)
    selection = {"run_id": run_id, "sha256": checksum}
    write_json(output_root / SOURCE.name / SELECTION, selection)
    return selection


def read_published():
    try:
        selection = read_json(OUTPUT_ROOT / SOURCE.name / SELECTION)
    except FileNotFoundError:
        return _read_source(ARCHIVE, ARCHIVE_SHA256, archive=True)
    run_id = selection["run_id"]
    if run_id == "archive":
        if selection["sha256"] != ARCHIVE_SHA256:
            raise ValueError("全组合归档发布记录校验失败")
        return _read_source(ARCHIVE, ARCHIVE_SHA256, archive=True)
    return _read_source(_location(OUTPUT_ROOT, run_id), selection["sha256"])
