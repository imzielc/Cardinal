"""best-effort audit trail of admin mutations backed by SQLite WAL `api_audit` table."""

from __future__ import annotations

import json
import time

from server.db import db

MAX_ENTRIES = 5000


class Audit:
    def log(self, actor: str, action: str, details: dict) -> None:
        now = int(time.time())
        entry = {
            "at": now,
            "actor": actor,
            "action": action,
            "details": details,
        }
        with db.transaction() as c:
            c.execute(
                "INSERT INTO api_audit (created_at, entry_json) VALUES (?, ?)",
                (float(now), json.dumps(entry)),
            )
            c.execute(
                "DELETE FROM api_audit WHERE id NOT IN "
                "(SELECT id FROM api_audit ORDER BY id DESC LIMIT ?)",
                (MAX_ENTRIES,),
            )

    def read(self, limit: int = 100) -> list[dict]:
        rows = db.query_all(
            "SELECT entry_json FROM api_audit ORDER BY id DESC LIMIT ?", (limit,)
        )
        out = []
        for r in rows:
            try:
                out.append(json.loads(r["entry_json"]))
            except json.JSONDecodeError:
                continue
        return out


audit = Audit()
