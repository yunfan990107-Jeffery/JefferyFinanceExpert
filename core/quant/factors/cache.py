"""Content-addressed on-disk cache for deterministic factor panels."""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from core.quant.contracts import FACTOR_INDEX_COLUMNS
from core.quant.factors.base import FactorDefinition, canonical_params


def factor_cache_path(
    cache_dir: Path,
    definition: FactorDefinition,
    bars: pd.DataFrame,
    params: Mapping[str, Any] | None,
) -> Path:
    """Return a cache path tied to factor identity and its exact input values."""
    input_columns = list(FACTOR_INDEX_COLUMNS) + list(definition.required_columns)
    input_hashes = pd.util.hash_pandas_object(
        bars.loc[:, input_columns], index=False, categorize=True
    ).to_numpy(dtype="uint64", copy=False)
    input_digest = hashlib.sha256(input_hashes.tobytes()).hexdigest()
    payload = json.dumps(
        {
            "name": definition.name,
            "version": definition.version,
            "params": json.loads(canonical_params(definition, params)),
            "input": input_digest,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    key = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    factor_dir = cache_dir / f"{definition.name.replace('.', '_')}_v{definition.version}"
    return factor_dir / f"{key}.parquet"


def read_factor_cache(path: Path) -> pd.DataFrame | None:
    """Read a cache entry; a damaged entry is treated as a cache miss."""
    if not path.exists():
        return None
    try:
        return pd.read_parquet(path)
    except (OSError, ValueError, ImportError):
        path.unlink(missing_ok=True)
        return None


def write_factor_cache(path: Path, frame: pd.DataFrame) -> None:
    """Atomically publish a parquet cache entry."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        frame.to_parquet(temporary, index=False, compression="zstd")
        if path.exists():
            return
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
