"""Append-only JSONL log of every action in a run.

Each line is one event. The log is what `agentloop rollback` reads to find the
commits a run made, and what a human reads to see what the agent did.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class ActionLog:
    def __init__(self, path: Path, run_id: str) -> None:
        self.path = path
        self.run_id = run_id
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._seq = len(self.read()) if self.path.exists() else 0

    def write(self, event: str, **data: Any) -> dict[str, Any]:
        self._seq += 1
        record = {
            "seq": self._seq,
            "ts": datetime.now(UTC).isoformat(timespec="seconds"),
            "run_id": self.run_id,
            "event": event,
            **data,
        }
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, default=str) + "\n")
        return record

    def read(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def commits(self) -> list[str]:
        """Commit SHAs this run created, oldest first. Reverts are excluded."""
        return [e["sha"] for e in self.read() if e["event"] == "commit"]
