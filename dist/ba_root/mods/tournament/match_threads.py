"""match_threads.py — registry of live match threads backed by SQLite WAL `discord_messages`."""

from __future__ import annotations

from server.db import db
from tournament.schema import MatchThreadsSchema


class MatchThreads:
    def get(self, season_id: str) -> dict[str, int]:
        return {
            rec["key"]: int(rec["message_id"])
            for rec in db.list_discord_messages(str(season_id), "match_thread")
            if rec["message_id"]
        }

    def set(self, season_id: str, threads: dict[str, int]) -> None:
        sid = str(season_id)
        with db.transaction() as c:
            c.execute(
                "DELETE FROM discord_messages WHERE kind = 'match_thread'"
            )
            for k, v in threads.items():
                c.execute(
                    "INSERT INTO discord_messages "
                    "(season_id, kind, msg_key, channel_id, message_id, extra_json, updated_at) "
                    "VALUES (?, 'match_thread', ?, 0, ?, '{}', strftime('%s','now'))",
                    (sid, str(k), int(v)),
                )

    def remove(self, season_id: str, key: str) -> int | None:
        rec = db.get_discord_message(str(season_id), "match_thread", str(key))
        if rec is None:
            return None
        tid = int(rec["message_id"])
        db.delete_discord_message(str(season_id), "match_thread", str(key))
        return tid

    def clear(self) -> None:
        db.execute("DELETE FROM discord_messages WHERE kind = 'match_thread'")

    def read(self) -> MatchThreadsSchema:
        rows = db.list_discord_messages(kind="match_thread")
        sid = rows[0]["season_id"] if rows else ""
        return MatchThreadsSchema(
            season_id=sid,
            threads={r["key"]: int(r["message_id"]) for r in rows},
        )


match_threads = MatchThreads()
