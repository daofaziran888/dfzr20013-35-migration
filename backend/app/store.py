"""Durable module records; a write transaction holds its snapshot through validation.

除了按模块存放的 JSON 记录（``modules`` 表），迁移/核销子系统还使用三类
持久化表：

- ``archive_snapshots``：上线迁移前留存的原数据库内容（只增不改）；
- ``domain_records``：按 ``(kind, code)`` 唯一存放的领域对象
  （付款台账、核销记录等），``PUT IF ABSENT`` 语义保证重复导入/重复核销幂等；
- ``domain_events``：迁移与核销的审计流水。
"""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3
from datetime import datetime, timezone

from app.seed import SEED_ROWS


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS archive_snapshots (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    payload TEXT NOT NULL
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS domain_records (
                    kind TEXT NOT NULL,
                    code TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (kind, code)
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS domain_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    kind TEXT,
                    code TEXT,
                    action TEXT NOT NULL,
                    ok INTEGER NOT NULL,
                    message TEXT,
                    payload TEXT
                )"""
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = self.read(db, module)
            token = self.active.set((db, module, records))
            try:
                yield
                db.execute(
                    "INSERT INTO modules (name, records) VALUES (?, ?) "
                    "ON CONFLICT(name) DO UPDATE SET records=excluded.records",
                    (module, json.dumps(records, ensure_ascii=False)),
                )
            finally:
                self.active.reset(token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, current, records = active
            return records if module == current else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    # ------------------------------------------------------------------
    # 归档快照（上线时留存原数据库内容，只追加、不覆盖）
    # ------------------------------------------------------------------
    def archive_save(self, snapshot_id: str, reason: str, payload: dict) -> dict:
        """保存一份归档快照；同一 id 已存在时原样保留，返回是否新建。"""
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with closing(self.connect()) as db, db:
            existing = db.execute(
                "SELECT id, created_at FROM archive_snapshots WHERE id=?", (snapshot_id,)
            ).fetchone()
            if existing:
                return {"id": snapshot_id, "created_at": existing[1], "created": False}
            created_at = _utc_now()
            db.execute(
                "INSERT INTO archive_snapshots (id, created_at, reason, payload) VALUES (?,?,?,?)",
                (snapshot_id, created_at, reason, encoded),
            )
        return {"id": snapshot_id, "created_at": created_at, "created": True}

    def archive_list(self) -> list[dict]:
        with closing(self.connect()) as db:
            rows = db.execute(
                "SELECT id, created_at, reason, length(payload) FROM archive_snapshots ORDER BY created_at"
            ).fetchall()
        return [
            {"id": rid, "created_at": created_at, "reason": reason, "payload_bytes": size}
            for rid, created_at, reason, size in rows
        ]

    def archive_get(self, snapshot_id: str) -> dict | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT id, created_at, reason, payload FROM archive_snapshots WHERE id=?",
                (snapshot_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "id": row[0],
            "created_at": row[1],
            "reason": row[2],
            "payload": json.loads(row[3]),
        }

    # ------------------------------------------------------------------
    # 领域记录（付款台账 / 核销记录等），幂等 upsert
    # ------------------------------------------------------------------
    def domain_put(self, kind: str, code: str, payload: dict) -> None:
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        active = self.active.get()
        if active:
            db = active[0]
            db.execute(
                "INSERT INTO domain_records (kind, code, payload, updated_at) VALUES (?,?,?,?) "
                "ON CONFLICT(kind, code) DO UPDATE SET payload=excluded.payload, "
                "updated_at=excluded.updated_at",
                (kind, code, encoded, _utc_now()),
            )
            return
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO domain_records (kind, code, payload, updated_at) VALUES (?,?,?,?) "
                "ON CONFLICT(kind, code) DO UPDATE SET payload=excluded.payload, "
                "updated_at=excluded.updated_at",
                (kind, code, encoded, _utc_now()),
            )

    def domain_put_if_absent(self, kind: str, code: str, payload: dict) -> bool:
        """仅当 (kind, code) 不存在时写入；返回是否真正写入（幂等键）。"""
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        active = self.active.get()
        db = active[0] if active else self.connect()
        try:
            cur = db.execute(
                "INSERT OR IGNORE INTO domain_records (kind, code, payload, updated_at) "
                "VALUES (?,?,?,?)",
                (kind, code, encoded, _utc_now()),
            )
            inserted = cur.rowcount > 0
            if not active:
                db.commit()
            return inserted
        finally:
            if not active:
                db.close()

    def domain_get(self, kind: str, code: str) -> dict | None:
        active = self.active.get()
        if active:
            db = active[0]
        else:
            db = self.connect()
        try:
            row = db.execute(
                "SELECT payload FROM domain_records WHERE kind=? AND code=?", (kind, code)
            ).fetchone()
            return json.loads(row[0]) if row else None
        finally:
            if not active:
                db.close()

    def domain_list(self, kind: str) -> list[dict]:
        with closing(self.connect()) as db:
            rows = db.execute(
                "SELECT code, payload FROM domain_records WHERE kind=? ORDER BY code", (kind,)
            ).fetchall()
        return [{"code": code, **json.loads(payload)} for code, payload in rows]

    def domain_delete(self, kind: str, code: str) -> bool:
        with closing(self.connect()) as db, db:
            cur = db.execute("DELETE FROM domain_records WHERE kind=? AND code=?", (kind, code))
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # 审计事件
    # ------------------------------------------------------------------
    def record_event(
        self,
        action: str,
        *,
        kind: str | None = None,
        code: str | None = None,
        ok: bool = True,
        message: str = "",
        payload: dict | None = None,
    ) -> None:
        encoded = json.dumps(payload or {}, ensure_ascii=False, sort_keys=True)
        active = self.active.get()
        if active:
            db = active[0]
            db.execute(
                "INSERT INTO domain_events (created_at, kind, code, action, ok, message, payload) "
                "VALUES (?,?,?,?,?,?,?)",
                (_utc_now(), kind, code, action, 1 if ok else 0, message, encoded),
            )
            return
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO domain_events (created_at, kind, code, action, ok, message, payload) "
                "VALUES (?,?,?,?,?,?,?)",
                (_utc_now(), kind, code, action, 1 if ok else 0, message, encoded),
            )

    def list_events(self, kind: str | None = None, code: str | None = None, limit: int = 200) -> list[dict]:
        sql = "SELECT created_at, kind, code, action, ok, message, payload FROM domain_events"
        clauses, params = [], []
        if kind:
            clauses.append("kind=?")
            params.append(kind)
        if code:
            clauses.append("code=?")
            params.append(code)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with closing(self.connect()) as db:
            rows = db.execute(sql, params).fetchall()
        return [
            {
                "created_at": r[0], "kind": r[1], "code": r[2], "action": r[3],
                "ok": bool(r[4]), "message": r[5], "payload": json.loads(r[6] or "{}"),
            }
            for r in rows
        ]

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
