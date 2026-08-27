"""Quant platform runtime configuration.

``QuantSettings`` is immutable. The Tushare token must never appear in
reprs, logs or reports — it is stored with ``repr=False`` and every log
site is expected to reference ``has_token`` instead of the raw value.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

#: Repository root = parents[2] of core/quant/config.py.
_PROJECT_ROOT = Path(__file__).resolve().parents[2]

DEFAULT_DB_PATH = _PROJECT_ROOT / "data" / "quant" / "quant.duckdb"
DEFAULT_RUNS_PATH = _PROJECT_ROOT / "data" / "quant" / "runs"


@dataclass(frozen=True)
class QuantSettings:
    """Resolved paths and credentials for quant services."""

    db_path: Path
    runs_path: Path
    tushare_token: str | None = field(default=None, repr=False)
    calls_per_minute: int = 180

    @property
    def has_token(self) -> bool:
        return bool(self.tushare_token)

    @classmethod
    def from_env(cls, environ: dict | None = None) -> "QuantSettings":
        """Build settings from environment variables with repo defaults.

        Reads ``QUANT_DB_PATH``, ``QUANT_RUNS_PATH`` and ``TUSHARE_TOKEN``;
        unspecified paths fall back to ``data/quant/`` under the repo root.
        """
        env = os.environ if environ is None else environ
        db_path = Path(env["QUANT_DB_PATH"]) if env.get("QUANT_DB_PATH") else DEFAULT_DB_PATH
        runs_path = (
            Path(env["QUANT_RUNS_PATH"]) if env.get("QUANT_RUNS_PATH") else DEFAULT_RUNS_PATH
        )
        return cls(
            db_path=db_path,
            runs_path=runs_path,
            tushare_token=env.get("TUSHARE_TOKEN") or None,
            calls_per_minute=180,
        )
