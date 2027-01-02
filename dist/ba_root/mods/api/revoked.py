"""revoked JWT ids backed by SQLite WAL `api_revoked` table."""

from __future__ import annotations

import time

from server.db import db

BUFFER_SECONDS = 60 * 60


class Revoked:
    def is_revoked(self, jti: str) -> bool:
        row = db.query_one(
            "SELECT 1 FROM api_revoked WHERE jti = ?", (str(jti),)
        )
        return row is not None

    def revoke(self, jti: str, exp: int) -> None:
        now = int(time.time())
        with db.transaction() as c:
            c.execute(
                "INSERT OR REPLACE INTO api_revoked (jti, expires_at) VALUES (?, ?)",
                (str(jti), float(exp)),
            )
            c.execute(
                "DELETE FROM api_revoked WHERE expires_at + ? <= ?",
                (BUFFER_SECONDS, now),
            )


revoked = Revoked()
