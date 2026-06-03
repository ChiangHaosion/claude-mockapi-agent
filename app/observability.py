"""Observability: one structured JSON log line per request, plus a SQLite row
for queryable per-agent usage and cost.

Kept deliberately simple (stdlib sqlite3 + stdout). Swap the sink here if you
later want Postgres, ClickHouse, or an OTel exporter.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import threading
import time
from dataclasses import asdict, dataclass


@dataclass
class UsageRecord:
    ts: float
    request_id: str | None
    agent: str
    model: str
    stream: bool
    status: int
    latency_ms: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_creation_tokens: int
    cost_usd: float | None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL,
    request_id TEXT,
    agent TEXT,
    model TEXT,
    stream INTEGER,
    status INTEGER,
    latency_ms INTEGER,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cache_read_tokens INTEGER,
    cache_creation_tokens INTEGER,
    cost_usd REAL
);
CREATE INDEX IF NOT EXISTS idx_usage_agent ON usage(agent);
CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage(ts);
"""


class Observer:
    def __init__(self, db_path: str) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def record(self, rec: UsageRecord) -> None:
        # Structured log line — ships to stdout, picked up by your log pipeline.
        sys.stdout.write(json.dumps({"event": "request", **asdict(rec)}) + "\n")
        sys.stdout.flush()
        with self._lock:
            self._conn.execute(
                "INSERT INTO usage (ts, request_id, agent, model, stream, status, latency_ms,"
                " input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens, cost_usd)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    rec.ts, rec.request_id, rec.agent, rec.model, int(rec.stream),
                    rec.status, rec.latency_ms, rec.input_tokens, rec.output_tokens,
                    rec.cache_read_tokens, rec.cache_creation_tokens, rec.cost_usd,
                ),
            )
            self._conn.commit()

    def usage_summary(self) -> list[dict]:
        """Aggregate totals per agent, most expensive first."""
        with self._lock:
            cur = self._conn.execute(
                "SELECT agent,"
                " COUNT(*) AS requests,"
                " SUM(input_tokens) AS input_tokens,"
                " SUM(output_tokens) AS output_tokens,"
                " SUM(cache_read_tokens) AS cache_read_tokens,"
                " SUM(cache_creation_tokens) AS cache_creation_tokens,"
                " ROUND(SUM(COALESCE(cost_usd, 0)), 4) AS cost_usd"
                " FROM usage GROUP BY agent ORDER BY cost_usd DESC"
            )
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
