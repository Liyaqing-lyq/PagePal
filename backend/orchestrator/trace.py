"""Agent 运行轨迹：每个节点把输入摘要/输出摘要/耗时/重试写进事件流。
前端编排面板订阅 SSE 实时展示；JSONL 落盘即"关键生成内容可定位可复现"的审计材料。"""

import json
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

from backend import config


class TraceBus:
    def __init__(self, run_id: Optional[str] = None):
        self.run_id = run_id or uuid.uuid4().hex[:12]
        self._subscribers: list = []
        self._file: Optional[Path] = None

    # ---- 事件 ----
    def emit(self, agent: str, event: str, **fields):
        record = {
            "run_id": self.run_id,
            "agent": agent,
            "event": event,          # start | ok | retry | fail | fallback
            "ts": round(time.time(), 3),
        }
        record.update(fields)
        self._persist(record)
        for cb in list(self._subscribers):
            try:
                cb(record)
            except Exception:
                self._subscribers.remove(cb)
        return record

    def step(self, agent: str, note: str = "", **inputs):
        """上下文管理器：自动包一层 start/ok/fail 和耗时统计。"""
        return _Step(self, agent, note, inputs)

    # ---- SSE 订阅 ----
    def subscribe(self, cb: Callable):
        self._subscribers.append(cb)

    def _persist(self, record):
        if self._file is None:
            self._file = config.TRACE_DIR / f"{self.run_id}.jsonl"
        with open(self._file, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")


class _Step:
    def __init__(self, bus: TraceBus, agent: str, note: str, inputs: dict):
        self.bus, self.agent, self.note = bus, agent, note
        self.inputs = inputs

    def __enter__(self):
        self.t0 = time.time()
        self.bus.emit(self.agent, "start", note=self.note, **self.inputs)
        return self

    def __exit__(self, exc_type, exc, tb):
        cost = round(time.time() - self.t0, 3)
        if exc is None:
            self.bus.emit(self.agent, "ok", cost_s=cost)
        else:
            self.bus.emit(self.agent, "fail", cost_s=cost, error=str(exc)[:300])
        return False  # 异常继续上抛，由 pipeline 决定降级


_global_bus = TraceBus()


def get_bus() -> TraceBus:
    return _global_bus
