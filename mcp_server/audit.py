"""Structured audit log: one JSON line per tool call to stdout (CloudWatch)."""
from __future__ import annotations

import json
import logging
import time

log = logging.getLogger("mcp.audit")


class Audit:
    def __init__(self, tool: str, user=None) -> None:
        self.tool = tool
        self.user = user
        self.t0 = time.perf_counter()

    def emit(self, decision: str, **extra) -> None:
        rec = {
            "type": "audit",
            "tool": self.tool,
            "decision": decision,
            "latency_ms": round((time.perf_counter() - self.t0) * 1000, 1),
        }
        if self.user is not None:
            rec.update(sub=self.user.sub, username=self.user.username, email=self.user.email,
                       client_id=self.user.client_id, groups=self.user.groups)
        rec.update(extra)
        log.info(json.dumps(rec, ensure_ascii=False, default=str))
