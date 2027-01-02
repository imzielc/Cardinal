"""ready-panel and bench-panel registry backed by SQLite WAL `discord_messages`."""

from __future__ import annotations

from server.db import db


class ReadyPanels:
    def get(self, season_id: str, match_key: str) -> dict | None:
        rec = db.get_discord_message(str(season_id), "ready_panel", str(match_key))
        if not rec:
            return None
        return {
            "message_id": int(rec["message_id"]),
            "channel_id": int(rec["channel_id"]),
            "can_force": bool(rec["extra"].get("can_force", False)),
        }

    def set(
        self,
        season_id: str,
        match_key: str,
        message_id: int,
        channel_id: int,
        can_force: bool = False,
    ) -> None:
        db.set_discord_message(
            str(season_id),
            "ready_panel",
            str(match_key),
            int(channel_id),
            int(message_id),
            extra={"can_force": bool(can_force)},
        )

    def update_can_force(self, season_id: str, match_key: str, can_force: bool) -> None:
        rec = db.get_discord_message(str(season_id), "ready_panel", str(match_key))
        if not rec:
            return
        extra = dict(rec["extra"])
        extra["can_force"] = bool(can_force)
        db.set_discord_message(
            str(season_id),
            "ready_panel",
            str(match_key),
            int(rec["channel_id"]),
            int(rec["message_id"]),
            extra=extra,
        )

    def remove(self, season_id: str, match_key: str) -> None:
        db.delete_discord_message(str(season_id), "ready_panel", str(match_key))

    def clear_season(self, season_id: str) -> None:
        db.execute(
            "DELETE FROM discord_messages WHERE season_id = ? AND kind = 'ready_panel'",
            (str(season_id),),
        )

    def items(self, season_id: str):
        for rec in db.list_discord_messages(str(season_id), "ready_panel"):
            yield rec["key"], {
                "message_id": int(rec["message_id"]),
                "channel_id": int(rec["channel_id"]),
                "can_force": bool(rec["extra"].get("can_force", False)),
            }


class BenchPanels:
    @staticmethod
    def _key(match_key: str, team: str) -> str:
        return f"{match_key}|{team}"

    def get(self, season_id: str, match_key: str, team: str) -> dict | None:
        rec = db.get_discord_message(
            str(season_id), "bench_panel", self._key(match_key, team)
        )
        if not rec:
            return None
        return {
            "message_id": int(rec["message_id"]),
            "channel_id": int(rec["channel_id"]),
            "out_discord_id": str(rec["extra"].get("out_discord_id") or ""),
        }

    def set(
        self,
        season_id: str,
        match_key: str,
        team: str,
        message_id: int,
        channel_id: int,
        out_discord_id: str,
    ) -> None:
        db.set_discord_message(
            str(season_id),
            "bench_panel",
            self._key(match_key, team),
            int(channel_id),
            int(message_id),
            extra={"out_discord_id": str(out_discord_id)},
        )

    def remove(self, season_id: str, match_key: str, team: str) -> None:
        db.delete_discord_message(
            str(season_id), "bench_panel", self._key(match_key, team)
        )

    def clear_season(self, season_id: str) -> None:
        db.execute(
            "DELETE FROM discord_messages WHERE season_id = ? AND kind = 'bench_panel'",
            (str(season_id),),
        )

    def items(self, season_id: str):
        for rec in db.list_discord_messages(str(season_id), "bench_panel"):
            if "|" not in rec["key"]:
                continue
            match_key, team = rec["key"].split("|", 1)
            yield match_key, team, {
                "message_id": int(rec["message_id"]),
                "channel_id": int(rec["channel_id"]),
                "out_discord_id": str(rec["extra"].get("out_discord_id") or ""),
            }


ready_panels = ReadyPanels()
bench_panels = BenchPanels()
