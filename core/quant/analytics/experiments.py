"""实验身份、版本与结果持久化。

- 运行身份由 ``core.quant.strategy.loader.run_identity`` 提供（策略哈希 +
  数据版本 + 引擎版本 + 种子），保证可复现。
- 持久化通过 Q0 冻结的 ``ExperimentStore`` 协议进行；本模块提供一个
  内存实现供测试与无 DuckDB 场景使用，真实存储由 Q1 数据平台接入。
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from core.quant.contracts import ExperimentStore


@dataclass
class RunRecord:
    """一次回测/寻优运行的元数据与状态。"""

    run_id: str
    metadata: dict[str, Any]
    status: str = "running"
    error: str | None = None


class InMemoryExperimentStore:
    """内存实验仓库：满足 ExperimentStore 协议，用于测试与离线分析。"""

    def __init__(self) -> None:
        self.runs: dict[str, RunRecord] = {}
        self.trades: dict[str, list[dict[str, Any]]] = {}
        self.equity: dict[str, list[dict[str, Any]]] = {}
        self.metrics: dict[str, dict[str, float]] = {}

    def begin_run(self, metadata: Mapping[str, Any]) -> str:
        run_id = metadata.get("run_id") or uuid.uuid4().hex
        self.runs[run_id] = RunRecord(run_id=run_id, metadata=dict(metadata))
        self.trades[run_id] = []
        self.equity[run_id] = []
        return run_id

    def save_trades(self, run_id: str, rows: Sequence[Mapping[str, Any]]) -> None:
        self.trades[run_id].extend(dict(row) for row in rows)

    def save_equity(self, run_id: str, rows: Sequence[Mapping[str, Any]]) -> None:
        self.equity[run_id].extend(dict(row) for row in rows)

    def save_metrics(self, run_id: str, metrics: Mapping[str, float]) -> None:
        self.metrics[run_id] = {k: float(v) for k, v in metrics.items()}

    def finish_run(self, run_id: str, status: str, error: str | None = None) -> None:
        record = self.runs[run_id]
        record.status = status
        record.error = error


def ensure_experiment_store(store: ExperimentStore | None) -> ExperimentStore:
    """无 store 时返回内存实现，便于 CLI/测试渐进接入。"""
    return store if store is not None else InMemoryExperimentStore()
