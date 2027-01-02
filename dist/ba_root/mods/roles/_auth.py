"""auth storage backed by SQLite WAL `auth_users` table."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from server import config
from server.db import db


class Auth:
    """auth storage class."""

    def read(self) -> dict:
        rows = db.query_all("SELECT key, value_json FROM auth_users")
        out: dict = {}
        for r in rows:
            try:
                out[r["key"]] = json.loads(r["value_json"])
            except json.JSONDecodeError:
                out[r["key"]] = None
        return out

    def commit(self, data: dict) -> None:
        with db.transaction() as c:
            for k, v in data.items():
                c.execute(
                    "INSERT OR REPLACE INTO auth_users (key, value_json) VALUES (?, ?)",
                    (str(k), json.dumps(v)),
                )

    def bootstrap(self) -> None:
        """initializes auth state or resets based on expiry."""
        if not config.otp_verification.enable:
            return

        ist = timezone(timedelta(hours=5, minutes=30))
        today = datetime.now(ist)
        future_deletion = today + timedelta(days=config.otp_verification.days)

        data = self.read()
        if "deletion" not in data or not data["deletion"]:
            self.commit({"deletion": future_deletion.isoformat(), "authentic": []})
            return
        deletion = datetime.fromisoformat(data["deletion"])
        if today >= deletion:
            self.commit({"deletion": future_deletion.isoformat(), "authentic": []})

    def authenticate(self, account_id: str) -> bool:
        """authenticate the account."""
        auth_data = self.read()
        authentic = auth_data.setdefault("authentic", [])
        if account_id not in authentic:
            authentic.append(account_id)
            db.execute(
                "INSERT OR REPLACE INTO auth_users (key, value_json) VALUES ('authentic', ?)",
                (json.dumps(authentic),),
            )
            return True
        return False

    def is_authentic(self, account_id: str) -> bool:
        """returns whether the account's authentic (handled by OTPs)."""
        auth_data = self.read()
        return account_id in (auth_data.get("authentic") or [])


auth = Auth()
