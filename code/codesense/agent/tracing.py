from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from .guardrails import redact_secrets


def _redact(obj: Any) -> Any:
    if isinstance(obj, str):
        return redact_secrets(obj)[0]
    if isinstance(obj, dict):
        return {k: _redact(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_redact(v) for v in obj]
    return obj


class Tracer:
    def __init__(self) -> None:
        self.t0 = time.perf_counter()
        self.request_id = uuid.uuid4().hex[:12]
        self.spans: list[dict] = []
        self.tool_calls: list[dict] = []
        self.llm_calls = 0

    @contextmanager
    def span(self, name: str, **info: Any) -> Iterator[dict]:
        start, extra = time.perf_counter(), dict(info)
        try:
            yield extra
        finally:
            self.spans.append({"name": name, "ms": round((time.perf_counter() - start) * 1000, 1), "info": extra})

    def tool(self, tool: str, args: dict, results: int, ms: float) -> None:
        self.tool_calls.append({"tool": tool, "args": args, "results": results, "ms": round(ms, 1)})

    def to_dict(self) -> dict:
        return {"request_id": self.request_id, "spans": self.spans, "tool_calls": self.tool_calls, "llm_calls": self.llm_calls,
                "total_ms": round((time.perf_counter() - self.t0) * 1000, 1)}

    def flush(self, path: Optional[Path], record: dict) -> None:
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            stamped = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "request_id": self.request_id,
                       **record, "trace": self.to_dict()}
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(_redact(stamped), ensure_ascii=False, default=str) + "\n")
        except OSError:
            pass
