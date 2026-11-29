"""Run or inspect a versioned offline study from the repository root."""
from __future__ import annotations

import argparse
from importlib import import_module
import json
from pathlib import Path
import subprocess
import sys
from time import perf_counter

from core.research_runs import ApprovedRun, run_study
from scripts.studies.common import ROOT


DEFAULT_OUTPUT = ROOT / "data/research_runs"
STUDIES = {
    "gold": "scripts.studies.gold",
    "index-exits": "scripts.studies.index_exits",
    "dividend-baseline": "scripts.studies.dividend_baseline",
}

# Each pair binds an audited extracted adapter to one sealed pre-extraction publication.
# Edits to the selected adapter, its inputs, parameters, runtime or shared runner produce a new identity.
APPROVED_RUNS = {
    "gold": ApprovedRun(
        "0876797def06676a2894cd2651b4e954cb178e9e32cb2237378ad676fa1e06e7",
        "6321fdfd29335a9f53d0f710064650033ad9f4cfd669cb3b2bee4b9c3c85a590",
        "db5a1faa9a5db8e56e509efda670707c7950e16e81710219762e09e28db363d7",
    ),
    "index-exits": ApprovedRun(
        "466fdc6fd92ac88ac4ebb2aaab25356b6a6fcc79112ad8176a33c527874c6991",
        "ff847372bfe28b90c49d7d53185ccc0319a7d8776977a0873385c3a0e9de3e6e",
        "5514cadfd8e1663655df5169d1e23ec90a9e912e685b581b0f72fec34f741f61",
    ),
}


def _adapter(key):
    if key not in STUDIES:
        raise ValueError(f"未知课题 {key}")
    return import_module(STUDIES[key])


def definition(key):
    study = _adapter(key).definition()
    if study.key != key:
        raise ValueError(f"课题登记不符：{key} / {study.key}")
    return study


def calculate(study, out):
    return _adapter(study.key).calculate(study, out)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", choices=STUDIES)
    parser.add_argument("--check", action="store_true", help="只读检查版本及已有结果")
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)
    started = perf_counter()
    try:
        study = definition(args.study)
        command = ["python", "-B", "-m", "scripts.run_study", args.study]
        if args.output_root.resolve() != DEFAULT_OUTPUT:
            command += ["--output-root", str(args.output_root)]
        result = run_study(study, args.output_root, lambda out: calculate(study, out),
                           check=args.check, command=command, approved=APPROVED_RUNS.get(args.study))
    except (OSError, ValueError, KeyError, ImportError, subprocess.CalledProcessError) as exc:
        result = {"study": args.study, "status": "failed", "reason": str(exc)}
    result["elapsed_seconds"] = round(perf_counter() - started, 4)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 2 if result["status"] in ("invalid", "busy", "failed") else 0


if __name__ == "__main__":
    sys.exit(main())
