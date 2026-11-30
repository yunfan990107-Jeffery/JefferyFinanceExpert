"""Local capacity checks and path-preserving compaction of audited D7 files."""

import os
from pathlib import Path
from uuid import uuid4

from .catalog import ROOTS, sha_file, source_path


GIB = 1024 ** 3
CAPACITY_LIMITS = ((6, 8), (4, 5))
D7_KEEP = "data/quant/research_cache/core-reversal-filter/3c53cfa42db06f0cd445"
D7_DUPLICATE = "data/quant/research_cache/core-reversal-filter/7292d2e3f398cb3a3f39"
D7_FILES = ("selected-events.parquet", *(f"scores-{year}.parquet" for year in range(2016, 2027)))


def capacity(root):
    """Report logical path sizes and sizes counted once per file identity."""
    root = Path(root).resolve()
    rows = {}
    for prefix, (warning, limit) in zip(ROOTS, CAPACITY_LIMITS, strict=True):
        folder = root / prefix
        logical, files = 0, 0
        identities = {}
        if folder.is_symlink() or folder.is_junction():
            raise ValueError(f"缓存目录不能重定向：{prefix}")
        for path in folder.rglob("*"):
            if path.is_symlink() or path.is_junction():
                raise ValueError(f"缓存目录内有重定向路径：{path.relative_to(root)}")
            if path.is_file():
                entry = source_path(root, path.relative_to(root).as_posix()).stat()
                identity = (entry.st_dev, entry.st_ino) if entry.st_ino else path
                identities.setdefault(identity, entry.st_size)
                logical += entry.st_size
                files += 1
        unique = sum(identities.values())
        rows[prefix] = {
            "files": files, "logical_bytes": logical, "unique_file_bytes": unique,
            "shared_file_bytes": logical - unique, "warning_bytes": warning * GIB,
            "limit_bytes": limit * GIB,
            "status": "limit" if unique >= limit * GIB else "warning" if unique >= warning * GIB else "ok",
        }
    return {"roots": rows}


def _identity(entry):
    return entry.st_dev, entry.st_ino, entry.st_size, entry.st_mtime_ns


def compact_d7(root, *, apply=False):
    """Keep both audited paths while sharing identical D7 files on one volume.

    D7 replaces output files atomically via its existing writer. A later
    replacement of one path therefore leaves the other path's bytes intact.
    """
    pairs = []
    for name in D7_FILES:
        kept = source_path(root, f"{D7_KEEP}/{name}")
        duplicate = source_path(root, f"{D7_DUPLICATE}/{name}")
        if not kept.is_file() or not duplicate.is_file():
            raise ValueError(f"D7 配对文件不完整：{name}")
        original, other = kept.stat(), duplicate.stat()
        checksum = sha_file(kept)
        if original.st_size != other.st_size or checksum != sha_file(duplicate):
            raise ValueError(f"D7 配对内容不同：{name}")
        already_linked = kept.samefile(duplicate)
        if not already_linked and (original.st_dev != other.st_dev or other.st_nlink != 1
                                   or original.st_nlink != 1):
            raise ValueError(f"D7 配对不在同一卷或存在额外链接：{name}")
        pairs.append((kept, duplicate, original, other, checksum, already_linked))

    rows = []
    for kept, duplicate, original, other, checksum, already_linked in pairs:
        released = 0
        if apply and not already_linked:
            staging = duplicate.with_name(f".{uuid4().hex}.d7-link")
            try:
                os.link(kept, staging)
                if (_identity(staging.stat()) != _identity(original)
                        or _identity(kept.stat()) != _identity(original)
                        or _identity(duplicate.stat()) != _identity(other)):
                    raise ValueError(f"D7 文件在校验后发生变化：{duplicate.name}")
                os.replace(staging, duplicate)
            finally:
                staging.unlink(missing_ok=True)
            if not kept.samefile(duplicate) or sha_file(duplicate) != checksum:
                raise ValueError(f"D7 去重后校验失败：{duplicate.name}")
            released = other.st_size
        rows.append(dict(name=duplicate.name, sha256=checksum, bytes=other.st_size,
                         was_shared=already_linked, released_file_bytes=released))
    return {
        "kept_dir": D7_KEEP, "duplicate_dir": D7_DUPLICATE, "files": rows, "applied": apply,
        "candidate_bytes": sum(row["bytes"] for row in rows if not row["was_shared"]),
        "released_file_bytes": sum(row["released_file_bytes"] for row in rows),
    }
