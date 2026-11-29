"""Execution helpers shared by offline study adapters."""
import ast
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
RESEARCH = Path("投资管理与规划/研究")
SHARED_CODE = ("scripts/studies/common.py", "core/research_runs.py",
               "core/strategy_platform/storage.py", "core/strategy_platform/locking.py")
PACKAGES = ("numpy", "pandas", "matplotlib", "pillow")


def literal_setting(path, name):
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise ValueError(f"{path.name} 缺少参数声明 {name}")


def run_steps(study, out, steps):
    env = {**os.environ, "PYTHONOPTIMIZE": "0", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    for step in steps:
        path = study.base / RESEARCH / study.folder / step
        subprocess.run([sys.executable, "-B", "-u", str(path), "--run-dir", str(out)],
                       cwd=study.base, env=env, stdout=sys.stderr, check=True)
    command = f"python -B -m scripts.run_study {study.key}"
    with (out / study.report).open("r+", encoding="utf-8") as report:
        report.seek(0, os.SEEK_END)
        report.write(f"\n\n复算命令（仓库根目录） `{command}`。输入版本及产物校验值见[运行清单](manifest.json)。\n")
