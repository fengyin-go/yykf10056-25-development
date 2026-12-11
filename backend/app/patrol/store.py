"""巡水路径领域的持久化仓库。

与通用模块仓库共用同一个 SQLite 文件（WORKBENCH_DB），但巡水域使用独立的
关系表；开闸事务内会直接回写 modules 表中的 progress / irrigate JSON 记录，
保证“水单 + 派单 + 田管进度回写”在同一个事务里提交。
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Iterator

from app.patrol import seed_data as seed

SCHEMA = """
CREATE TABLE IF NOT EXISTS patrol_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS patrol_canals (
    id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS patrol_gates (
    id TEXT PRIMARY KEY,
    canal_id TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS patrol_segments (
    id TEXT PRIMARY KEY,
    canal_id TEXT NOT NULL,
    gate_id TEXT NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS patrol_blockages (
    id TEXT PRIMARY KEY,
    segment_id TEXT NOT NULL,
    gate_id TEXT NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS patrol_valves (
    id TEXT PRIMARY KEY,
    canal_id TEXT NOT NULL,
    gate_id TEXT NOT NULL,
    state TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS patrol_dispatches (
    id TEXT PRIMARY KEY,
    dispatch_no TEXT NOT NULL UNIQUE,
    canal_id TEXT NOT NULL,
    gate_id TEXT NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS patrol_reports (
    id TEXT PRIMARY KEY,
    seq INTEGER NOT NULL,
    canal_id TEXT NOT NULL,
    gate_id TEXT,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS patrol_inspections (
    id TEXT PRIMARY KEY,
    inspection_no TEXT NOT NULL,
    kind TEXT NOT NULL,
    canal_id TEXT NOT NULL,
    gate_id TEXT NOT NULL,
    dispatch_id TEXT,
    checked_at TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS patrol_applications (
    id TEXT PRIMARY KEY,
    application_no TEXT NOT NULL UNIQUE,
    dispatch_id TEXT NOT NULL,
    gate_id TEXT NOT NULL,
    canal_id TEXT NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS patrol_orders (
    id TEXT PRIMARY KEY,
    order_no TEXT NOT NULL UNIQUE,
    dispatch_id TEXT NOT NULL UNIQUE,
    gate_id TEXT NOT NULL,
    canal_id TEXT NOT NULL,
    status TEXT NOT NULL,
    idempotency_key TEXT,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS patrol_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,
    entity_id TEXT,
    action TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class PatrolStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path or os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(SCHEMA)
            # 与通用 Store 共用 modules 表；独立使用巡水服务时也保证表存在。
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            # 先确保通用模块仓库完成建表与 SEED_ROWS 写入（同一 SQLite 文件），
            # 这样巡水场景的进度/灌溉补齐行在任何导入/启动方式下（含 TestClient
            # 不触发 startup 事件）都能合并进 modules 快照。
            try:
                from app.store import store as _generic_store  # noqa: F401
            except Exception:
                pass
            self._seed(db)

    def sync_legacy_rows(self) -> None:
        """供应用启动、通用模块种子就绪后调用：补齐巡水场景的进度/灌溉行。"""
        with self.connect() as db:
            self._sync_legacy_module_rows(db)

    def connect(self) -> sqlite3.Connection:
        # isolation_level=None：由服务层显式 BEGIN IMMEDIATE / COMMIT。
        conn = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    # ---- 种子 ---------------------------------------------------------
    def _seed(self, db: sqlite3.Connection) -> None:
        version = db.execute(
            "SELECT value FROM patrol_meta WHERE key='seed_version'"
        ).fetchone()
        if version is None:
            db.execute(
                "INSERT INTO patrol_meta(key, value) VALUES('seed_version', ?)",
                (seed.SEED_VERSION,),
            )
            self._insert_seed_rows(db)
        # 通用模块里的巡水待办 / 灌溉安排场景行每次启动都补齐（只增不改）。
        self._sync_legacy_module_rows(db)

    def _insert_seed_rows(self, db: sqlite3.Connection) -> None:
        for row in seed.CANALS:
            db.execute(
                "INSERT OR IGNORE INTO patrol_canals(id, payload) VALUES(?,?)",
                (row["id"], json.dumps(row, ensure_ascii=False)),
            )
        for row in seed.GATES:
            db.execute(
                "INSERT OR IGNORE INTO patrol_gates(id, canal_id, payload) VALUES(?,?,?)",
                (row["id"], row["canal_id"], json.dumps(row, ensure_ascii=False)),
            )
        for row in seed.SEGMENTS:
            db.execute(
                "INSERT OR IGNORE INTO patrol_segments(id, canal_id, gate_id, status, payload) VALUES(?,?,?,?,?)",
                (
                    row["id"],
                    row["canal_id"],
                    row["gate_id"],
                    row["status"],
                    json.dumps(row, ensure_ascii=False),
                ),
            )
        for row in seed.BLOCKAGES:
            db.execute(
                "INSERT OR IGNORE INTO patrol_blockages(id, segment_id, gate_id, status, payload) VALUES(?,?,?,?,?)",
                (
                    row["id"],
                    row["segment_id"],
                    row["gate_id"],
                    row["status"],
                    json.dumps(row, ensure_ascii=False),
                ),
            )
        for row in seed.VALVES:
            db.execute(
                "INSERT OR IGNORE INTO patrol_valves(id, canal_id, gate_id, state, payload) VALUES(?,?,?,?,?)",
                (
                    row["id"],
                    row["canal_id"],
                    row["gate_id"],
                    row["state"],
                    json.dumps(row, ensure_ascii=False),
                ),
            )
        for row in seed.DISPATCHES:
            db.execute(
                "INSERT OR IGNORE INTO patrol_dispatches(id, dispatch_no, canal_id, gate_id, status, payload) "
                "VALUES(?,?,?,?,?,?)",
                (
                    row["id"],
                    row["dispatch_no"],
                    row["canal_id"],
                    row["gate_id"],
                    row["status"],
                    json.dumps(row, ensure_ascii=False),
                ),
            )
        for row in seed.REPORTS:
            db.execute(
                "INSERT OR IGNORE INTO patrol_reports(id, seq, canal_id, gate_id, payload) VALUES(?,?,?,?,?)",
                (
                    row["id"],
                    row["seq"],
                    row["canal_id"],
                    row.get("gate_id"),
                    json.dumps(row, ensure_ascii=False),
                ),
            )
        for row in seed.INSPECTIONS:
            db.execute(
                "INSERT OR IGNORE INTO patrol_inspections(id, inspection_no, kind, canal_id, gate_id, "
                "dispatch_id, checked_at, payload) VALUES(?,?,?,?,?,?,?,?)",
                (
                    row["id"],
                    row["inspection_no"],
                    row["kind"],
                    row["canal_id"],
                    row["gate_id"],
                    row.get("dispatch_id"),
                    row["checked_at"],
                    json.dumps(row, ensure_ascii=False),
                ),
            )
        self.add_event(
            db, "scenario", "seed", "scenario_seeded",
            {"version": seed.SEED_VERSION, "gates": len(seed.GATES)},
            at=seed.T_BRIDGE_REPORT,
        )

    def _sync_legacy_module_rows(self, db: sqlite3.Connection) -> None:
        """把巡水场景的进度 / 灌溉安排行补进通用模块 JSON 仓库。"""
        self._merge_module_rows(db, "progress", seed.LEGACY_PROGRESS_ROWS)
        self._merge_module_rows(db, "irrigate", seed.LEGACY_IRRIGATE_ROWS)

    @staticmethod
    def _merge_module_rows(db: sqlite3.Connection, module: str, extra: list[dict[str, Any]]) -> None:
        try:
            row = db.execute("SELECT records FROM modules WHERE name=?", (module,)).fetchone()
        except sqlite3.OperationalError:
            return
        if row is None:
            return
        records = json.loads(row["records"])
        existing_ids = {int(r.get("id", 0)) for r in records}
        changed = False
        for extra_row in extra:
            if int(extra_row["id"]) not in existing_ids:
                records.append(extra_row)
                existing_ids.add(int(extra_row["id"]))
                changed = True
        if changed:
            db.execute(
                "UPDATE modules SET records=? WHERE name=?",
                (json.dumps(records, ensure_ascii=False), module),
            )

    # ---- 事件 / 通用读取 ----------------------------------------------
    @staticmethod
    def add_event(
        db: sqlite3.Connection,
        entity_type: str,
        entity_id: str | None,
        action: str,
        payload: dict[str, Any] | None = None,
        at: str | None = None,
    ) -> int:
        from app.patrol.timeutil import now_cst_iso

        cur = db.execute(
            "INSERT INTO patrol_events(entity_type, entity_id, action, payload, created_at) "
            "VALUES(?,?,?,?,?)",
            (
                entity_type,
                entity_id,
                action,
                json.dumps(payload or {}, ensure_ascii=False),
                at or now_cst_iso(),
            ),
        )
        return int(cur.lastrowid)

    @staticmethod
    def _rows(db: sqlite3.Connection, table: str, order: str = "id") -> list[dict[str, Any]]:
        rows = db.execute(f"SELECT payload FROM {table} ORDER BY {order}").fetchall()
        return [json.loads(r["payload"]) for r in rows]

    def table_rows(self, table: str, order: str = "id") -> list[dict[str, Any]]:
        with self.connect() as db:
            return self._rows(db, table, order)

    def get_payload(self, table: str, key_column: str, key: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute(
                f"SELECT payload FROM {table} WHERE {key_column}=?", (key,)
            ).fetchone()
            return json.loads(row["payload"]) if row else None

    def find_by_column(self, table: str, column: str, value: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute(
                f"SELECT payload FROM {table} WHERE {column}=?", (value,)
            ).fetchone()
            return json.loads(row["payload"]) if row else None

    def events(self, limit: int = 200) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT id, entity_type, entity_id, action, payload, created_at "
                "FROM patrol_events ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            result = []
            for r in rows:
                item = dict(r)
                item["payload"] = json.loads(item["payload"])
                result.append(item)
            return list(reversed(result))


store = PatrolStore()
