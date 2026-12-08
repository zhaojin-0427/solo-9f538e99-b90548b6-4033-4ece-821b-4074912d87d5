"""SQLite 存单：穿综单、排单方案、实穿回报与提综表全部落库。

关键不变量：
- orders 一行即一张穿综单，order_no 主键；排单结果只在开单时写入一次，
  之后没有任何更新 plan 的路径（一单只签发一次）。
- orders.issued_report_id 只在第一张“合格实穿回报”签发提综表时写入，
  用 ``WHERE issued_report_id IS NULL`` 保证只签发一次。
- reports 以 (order_no, threading_hash, status='accepted') 支持
  “同样穿法重报取原表”的幂等查询。
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import threading
from datetime import datetime
from typing import Any

from .solver import OBJECTIVE_LABELS

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    order_no            TEXT PRIMARY KEY,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    title               TEXT,
    objective           TEXT NOT NULL,
    status              TEXT NOT NULL,              -- planned | plan_failed
    spec_json           TEXT NOT NULL,
    plan_json           TEXT,
    plan_hash           TEXT,
    failure_reasons_json TEXT,
    lift_table_json     TEXT,                       -- 已签发的实穿提综表（首次合格回报）
    issued_report_id    INTEGER
);

CREATE TABLE IF NOT EXISTS reports (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no            TEXT NOT NULL REFERENCES orders(order_no),
    created_at          TEXT NOT NULL,
    reporter            TEXT,
    note                TEXT,
    threading_hash      TEXT NOT NULL,
    thread_frames_json  TEXT NOT NULL,
    status              TEXT NOT NULL,              -- accepted | rejected | blocked_change
    reasons_json        TEXT,
    metrics_json        TEXT,
    lift_table_json     TEXT,
    idempotent_of       INTEGER
);

CREATE INDEX IF NOT EXISTS idx_reports_order_hash
    ON reports(order_no, threading_hash, status);
CREATE INDEX IF NOT EXISTS idx_reports_order
    ON reports(order_no, id);
"""


def now_iso() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")


class Store:
    def __init__(self, path: str):
        self.path = path
        if path != ":memory:":
            parent = os.path.dirname(os.path.abspath(path))
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    # ------------------------------------------------------------------ orders
    def new_order_no(self) -> str:
        today = datetime.now().strftime("%Y%m%d")
        with self._lock:
            for _ in range(10):
                no = f"CZ{today}-{secrets.token_hex(3).upper()}"
                row = self.conn.execute(
                    "SELECT 1 FROM orders WHERE order_no=?", (no,)
                ).fetchone()
                if row is None:
                    return no
        raise RuntimeError("无法生成唯一单号")  # pragma: no cover

    def insert_order(
        self,
        order_no: str,
        *,
        title: str | None,
        objective: str,
        status: str,
        spec: dict[str, Any],
        plan: dict[str, Any] | None,
        plan_hash: str | None,
        failure_reasons: list[str] | None,
    ) -> None:
        ts = now_iso()
        with self._lock:
            self.conn.execute(
                """
                INSERT INTO orders
                  (order_no, created_at, updated_at, title, objective, status,
                   spec_json, plan_json, plan_hash, failure_reasons_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order_no,
                    ts,
                    ts,
                    title,
                    objective,
                    status,
                    json.dumps(spec, ensure_ascii=False),
                    json.dumps(plan, ensure_ascii=False) if plan is not None else None,
                    plan_hash,
                    json.dumps(failure_reasons, ensure_ascii=False)
                    if failure_reasons is not None
                    else None,
                ),
            )
            self.conn.commit()

    def get_order_row(self, order_no: str) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM orders WHERE order_no=?", (order_no,)
            ).fetchone()

    def list_order_rows(self, limit: int = 100) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM orders ORDER BY rowid DESC LIMIT ?", (limit,)
            ).fetchall()

    def issue_table(self, order_no: str, report_id: int, lift_table: list[dict]) -> bool:
        """首次合格实穿签发提综表；已签发则返回 False（一单只签发一次）。"""
        with self._lock:
            cur = self.conn.execute(
                """
                UPDATE orders
                   SET issued_report_id=?, lift_table_json=?, updated_at=?
                 WHERE order_no=? AND issued_report_id IS NULL
                """,
                (
                    report_id,
                    json.dumps(lift_table, ensure_ascii=False),
                    now_iso(),
                    order_no,
                ),
            )
            self.conn.commit()
            return cur.rowcount == 1

    # ----------------------------------------------------------------- reports
    def insert_report(
        self,
        order_no: str,
        *,
        threading_hash: str,
        thread_frames: list[int],
        status: str,
        reporter: str | None,
        note: str | None,
        reasons: list[str] | None,
        metrics: dict[str, Any] | None,
        lift_table: list[dict[str, Any]] | None,
        idempotent_of: int | None = None,
    ) -> int:
        with self._lock:
            cur = self.conn.execute(
                """
                INSERT INTO reports
                  (order_no, created_at, reporter, note, threading_hash,
                   thread_frames_json, status, reasons_json, metrics_json,
                   lift_table_json, idempotent_of)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order_no,
                    now_iso(),
                    reporter,
                    note,
                    threading_hash,
                    json.dumps(thread_frames, separators=(",", ":")),
                    status,
                    json.dumps(reasons, ensure_ascii=False) if reasons is not None else None,
                    json.dumps(metrics, ensure_ascii=False) if metrics is not None else None,
                    json.dumps(lift_table, ensure_ascii=False) if lift_table is not None else None,
                    idempotent_of,
                ),
            )
            self.conn.commit()
            return int(cur.lastrowid)

    def find_accepted_report(self, order_no: str, threading_hash: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                """
                SELECT * FROM reports
                 WHERE order_no=? AND threading_hash=? AND status='accepted'
                 ORDER BY id ASC LIMIT 1
                """,
                (order_no, threading_hash),
            ).fetchone()
            return report_to_dict(row) if row else None

    def get_report(self, report_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM reports WHERE id=?", (report_id,)
            ).fetchone()
            return report_to_dict(row) if row else None

    def list_reports(self, order_no: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM reports WHERE order_no=? ORDER BY id ASC", (order_no,)
            ).fetchall()
            return [report_to_dict(r) for r in rows]


# ---------------------------------------------------------------------------
# 行 -> API 字典
# ---------------------------------------------------------------------------

def _loads(value: str | None) -> Any:
    return json.loads(value) if value is not None else None


def order_to_dict(row: sqlite3.Row, *, reports: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    plan = _loads(row["plan_json"])
    lift_table = _loads(row["lift_table_json"])
    failure_reasons = _loads(row["failure_reasons_json"])
    report_list = reports if reports is not None else []
    accepted = [r for r in report_list if r["status"] == "accepted"]
    return {
        "order_no": row["order_no"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "title": row["title"],
        "objective": row["objective"],
        "objective_label": OBJECTIVE_LABELS.get(row["objective"], row["objective"]),
        "status": row["status"],
        "table_issued": row["issued_report_id"] is not None,
        "spec": _loads(row["spec_json"]),
        "plan": plan,
        "plan_hash": row["plan_hash"],
        "failure_reasons": failure_reasons,
        "lift_table": lift_table,
        "issued_report_id": row["issued_report_id"],
        "report_count": len(report_list),
        "accepted_report_count": len(accepted),
        "links": {
            "self": f"/api/orders/{row['order_no']}",
            "reports": f"/api/orders/{row['order_no']}/reports",
            "docs": "/docs",
        },
    }


def report_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "report_id": row["id"],
        "order_no": row["order_no"],
        "created_at": row["created_at"],
        "reporter": row["reporter"],
        "note": row["note"],
        "threading_hash": row["threading_hash"],
        "thread_frames": _loads(row["thread_frames_json"]),
        "status": row["status"],
        "reasons": _loads(row["reasons_json"]) or [],
        "metrics": _loads(row["metrics_json"]),
        "lift_table": _loads(row["lift_table_json"]),
        "idempotent_of": row["idempotent_of"],
    }
