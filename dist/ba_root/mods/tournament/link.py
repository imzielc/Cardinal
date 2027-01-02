"""link.py — binds a discord account to an in-game account, backed by SQLite WAL."""

from __future__ import annotations

import secrets
import time

from server.db import db
from tournament.schema import LinkCodeSchema, LinkedSchema

LINK_EXPIRE_SECONDS = 24 * 3600


class Link:
    """short-lived codes and the permanent links they produce."""

    def __init__(self) -> None:
        self.bootstrap()

    def bootstrap(self) -> None:
        db.init()

    def read(self) -> LinkedSchema:
        self._prune()
        codes = {
            r["code"]: LinkCodeSchema(
                discord_id=r["discord_id"],
                expires_at=r["expires_at"],
            )
            for r in db.query_all("SELECT code, discord_id, expires_at FROM link_codes")
        }
        links = {
            r["discord_id"]: r["account_id"]
            for r in db.query_all("SELECT discord_id, account_id FROM account_links")
        }
        return LinkedSchema(codes=codes, links=links)

    def commit(self, data: LinkedSchema) -> None:
        with db.transaction() as c:
            c.execute("DELETE FROM link_codes")
            for code, entry in data.codes.items():
                c.execute(
                    "INSERT INTO link_codes (code, discord_id, expires_at) VALUES (?, ?, ?)",
                    (str(code), str(entry.discord_id), float(entry.expires_at)),
                )
            c.execute("DELETE FROM account_links")
            for did, aid in data.links.items():
                c.execute(
                    "INSERT INTO account_links (discord_id, account_id) VALUES (?, ?)",
                    (str(did), str(aid)),
                )

    # ---- reading ----

    def is_linked(self, discord_id: str) -> bool:
        row = db.query_one(
            "SELECT 1 FROM account_links WHERE discord_id = ?",
            (str(discord_id),),
        )
        return row is not None

    def account_of(self, discord_id: str) -> str | None:
        row = db.query_one(
            "SELECT account_id FROM account_links WHERE discord_id = ?",
            (str(discord_id),),
        )
        return row["account_id"] if row else None

    def discord_of(self, account_id: str) -> str | None:
        row = db.query_one(
            "SELECT discord_id FROM account_links WHERE account_id = ?",
            (str(account_id),),
        )
        return row["discord_id"] if row else None

    # ---- codes ----

    def issue_code(self, discord_id: str) -> str:
        did = str(discord_id)
        with db.transaction() as c:
            c.execute("DELETE FROM link_codes WHERE expires_at <= ?", (time.time(),))
            c.execute("DELETE FROM link_codes WHERE discord_id = ?", (did,))
            code = f"{secrets.randbelow(1_000_000):06d}"
            while c.execute("SELECT 1 FROM link_codes WHERE code = ?", (code,)).fetchone():
                code = f"{secrets.randbelow(1_000_000):06d}"
            c.execute(
                "INSERT INTO link_codes (code, discord_id, expires_at) VALUES (?, ?, ?)",
                (code, did, time.time() + LINK_EXPIRE_SECONDS),
            )
        return code

    def redeem(self, code: str, account_id: str) -> str | None:
        aid = str(account_id)
        with db.transaction() as c:
            c.execute("DELETE FROM link_codes WHERE expires_at <= ?", (time.time(),))
            row = c.execute(
                "SELECT discord_id FROM link_codes WHERE code = ?", (str(code),)
            ).fetchone()
            if row is None:
                return None
            did = row["discord_id"]
            c.execute("DELETE FROM link_codes WHERE code = ?", (str(code),))
            # Clear any existing binding for the same account_id before rebinding.
            c.execute("DELETE FROM account_links WHERE account_id = ?", (aid,))
            c.execute(
                "INSERT OR REPLACE INTO account_links (discord_id, account_id) VALUES (?, ?)",
                (did, aid),
            )
        return did

    def unlink(self, discord_id: str) -> bool:
        cur = db.execute(
            "DELETE FROM account_links WHERE discord_id = ?",
            (str(discord_id),),
        )
        return cur.rowcount > 0

    def relink(self, discord_id: str, new_account_id: str) -> bool:
        did = str(discord_id)
        new_aid = str(new_account_id)
        with db.transaction() as c:
            cur = c.execute(
                "SELECT account_id FROM account_links WHERE discord_id = ?", (did,)
            ).fetchone()
            if cur and cur["account_id"] == new_aid:
                return False
            c.execute("DELETE FROM account_links WHERE account_id = ?", (new_aid,))
            c.execute(
                "INSERT OR REPLACE INTO account_links (discord_id, account_id) VALUES (?, ?)",
                (did, new_aid),
            )
        return True

    @staticmethod
    def _prune() -> None:
        db.execute("DELETE FROM link_codes WHERE expires_at <= ?", (time.time(),))


link = Link()
