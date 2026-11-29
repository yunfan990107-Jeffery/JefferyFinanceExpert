"""Content-addressed, locally published runs for independent offline studies."""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
from tempfile import TemporaryDirectory

from core.strategy_platform.locking import worker_lock
from core.strategy_platform.storage import digest, read_json, sha_file, write_json


@dataclass(frozen=True)
class Study:
    key: str
    folder: str
    base: Path
    inputs: tuple[str, ...]
    code: tuple[str, ...]
    parameters: dict
    packages: tuple[str, ...]
    required: tuple[str, ...]
    report: str
    pinned_inputs: tuple[tuple[str, str], ...] = ()

    def identity(self):
        # digest() also serves UI JSON and normalizes non-finite floats to null.
        # An experiment with ambiguous parameters must never acquire a cache key.
        parameters = json.loads(json.dumps(self.parameters, allow_nan=False))
        inputs = {p: sha_file(self.base / p) for p in self.inputs}
        for name, expected in self.pinned_inputs:
            if inputs.get(name) != expected:
                raise ValueError(f"上游输入与冻结清单不符：{name}")
        return {
            "schema": 1, "study": self.key, "parameters": parameters,
            "inputs": inputs,
            "code": {p: sha_file(self.base / p) for p in self.code},
            "python": platform.python_version(), "system": platform.system(),
            "machine": platform.machine(),
            "packages": {name: version(name) for name in self.packages},
            "required": sorted(set((*self.required, self.report))),
        }


@dataclass(frozen=True)
class ApprovedRun:
    """One audited identity transition; both identities and the old seal are full SHA-256."""
    current_id: str
    run_id: str
    manifest_hash: str


def _location(path, base):
    try:
        return Path(os.path.relpath(path, base)).as_posix()
    except ValueError:  # Different Windows volumes.
        return path.resolve().as_posix()


def _files(folder):
    files = {}
    for path in folder.rglob("*"):
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"产物含外部路径链接：{path.name}")
        if path.is_file() and path != folder / "manifest.json":
            files[path.relative_to(folder).as_posix()] = path
    return files


def inspect_stored_run(folder: Path) -> dict:
    """Read and verify a published run independently of the installed study version."""
    folder = Path(folder)
    try:
        if folder.is_symlink() or folder.is_junction():
            raise ValueError("运行目录为外部路径链接")
        manifest = read_json(folder / "manifest.json")
        seal = manifest.pop("manifest_hash")
        # digest() normalizes NaN to null. Reject that ambiguity in stored evidence as well.
        json.dumps(manifest, allow_nan=False)
        if digest(manifest) != seal:
            raise ValueError("manifest.json 内容校验失败")
        identity = manifest["identity"]
        if (digest(identity) != folder.name or manifest["run_id"] != folder.name
                or manifest["status"] != "complete" or manifest["verification"]["passed"] is not True):
            raise ValueError("manifest.json 身份或验证状态不符")
        if not isinstance(identity["required"], list) or not identity["required"]:
            raise ValueError("manifest.json 缺少必备产物声明")
        files = _files(folder)
        expected = manifest["artifacts"]
        differences = (set(expected) ^ set(files)) | (set(identity["required"]) - set(files))
        if differences:
            raise ValueError("产物清单不符：" + ", ".join(sorted(differences)))
        for name, path in files.items():
            if path.stat().st_size != expected[name]["bytes"] or sha_file(path) != expected[name]["sha256"]:
                raise ValueError("产物校验失败：" + name)
    except (OSError, TypeError, KeyError, AttributeError) as error:
        raise ValueError(f"运行清单或产物读取失败：{error}") from error
    manifest["manifest_hash"] = seal
    return manifest


def _inspect(folder, approved_hash=None):
    if not os.path.lexists(folder):
        return "missing", "尚无此版本的已验证结果"
    try:
        manifest = inspect_stored_run(folder)
        if approved_hash is not None and manifest["manifest_hash"] != approved_hash:
            raise ValueError("历史运行与已验收的清单不符")
    except ValueError as error:
        return "invalid", str(error)
    return "reusable", "身份、清单及全部产物已通过校验"


def run_study(study, output_root, compute, *, check=False, command=None, approved: ApprovedRun | None = None):
    identity = study.identity()
    run_id = digest(identity)
    parent = Path(output_root).resolve() / study.folder
    target = parent / run_id
    archived_hash = None
    if approved and approved.current_id == run_id and not os.path.lexists(target):
        archive = parent / approved.run_id
        if archive.parent == parent and os.path.lexists(archive):
            target, archived_hash = archive, approved.manifest_hash
    result = dict(study=study.key, run_id=target.name, computed=False, new_result_bytes=0,
                  report=_location(target / study.report, study.base),
                  manifest=_location(target / "manifest.json", study.base))
    if archived_hash is not None:
        result["requested_run_id"] = run_id
    status, reason = _inspect(target, archived_hash)
    if check or status != "missing" or archived_hash is not None:
        return dict(result, status=status, reason=reason)

    with ExitStack() as stack:
        try:
            stack.enter_context(worker_lock(parent / ".locks" / run_id))
        except ValueError:
            return dict(result, status="busy", reason="同版本正在计算，请稍后查询")
        status, reason = _inspect(target)
        if status != "missing":
            return dict(result, status=status, reason=reason)

        with TemporaryDirectory(dir=parent, prefix=".pending-") as scratch:
            stage = Path(scratch) / "result"
            stage.mkdir()
            verification = compute(stage)
            if verification.get("passed") is not True:
                raise ValueError("课题验算未通过")
            files = _files(stage)
            missing = set(identity["required"]) - set(files)
            if missing:
                raise ValueError("缺少产物：" + ", ".join(sorted(missing)))
            artifacts = {name: {"sha256": sha_file(p), "bytes": p.stat().st_size}
                         for name, p in sorted(files.items())}
            if study.identity() != identity:
                raise ValueError("计算期间输入、代码或依赖发生变化")
            manifest = dict(status="complete", run_id=run_id, identity=identity,
                            command=command, created_at=datetime.now(timezone.utc).isoformat(),
                            artifacts=artifacts, verification=verification)
            write_json(stage / "manifest.json", dict(manifest, manifest_hash=digest(manifest)))
            size = sum(row["bytes"] for row in artifacts.values()) + (stage / "manifest.json").stat().st_size
            if stage.resolve().parent.parent != parent.resolve() or target.parent.resolve() != parent.resolve():
                raise ValueError("发布路径超出课题目录")
            stage.rename(target)
    return dict(result, status="complete", computed=True, new_result_bytes=size,
                reason="已计算、验证并发布")
