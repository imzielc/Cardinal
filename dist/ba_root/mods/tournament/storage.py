"""storages for handling tournament data, backed by SQLite WAL `seasons` + `meta`."""

from __future__ import annotations

from server.db import db
from server.enums import TournamentStage
from server.storage import DATA_DIR
from tournament.schema import SeasonSchema, SeasonsSchema

# Kept for legacy paths (stats/graphics/backup).
SEASONS_DIR = DATA_DIR / "tournament" / "seasons"


class Seasons:
    """reads/writes season state."""

    def bootstrap(self) -> None:
        """ensures meta defaults exist and backfills champion/team_count."""
        db.init()
        with db.transaction() as c:
            c.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('active_season', '0')")
            c.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('panel_channel_id', '0')")
            c.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('panel_message_id', '0')")

    def read(self, external_path=None) -> SeasonsSchema:
        meta_rows = db.query_all("SELECT key, value FROM meta")
        meta = {r["key"]: r["value"] for r in meta_rows}
        season_rows = db.query_all("SELECT * FROM seasons ORDER BY CAST(id AS INTEGER) ASC")
        seasons_map: dict[str, SeasonSchema] = {}
        for r in season_rows:
            seasons_map[r["id"]] = SeasonSchema.from_dict({
                "series": r["series"],
                "type": r["type"],
                "mode": r["mode"],
                "stage": r["stage"],
                "created_at": r["created_at"],
                "completed_at": r["completed_at"],
                "participant_role_id": r["participant_role_id"],
                "champion": r["champion"],
                "team_count": r["team_count"],
            })
        return SeasonsSchema(
            active_season=str(meta.get("active_season") or "0"),
            seasons=seasons_map,
            panel_channel_id=int(meta.get("panel_channel_id") or 0),
            panel_message_id=int(meta.get("panel_message_id") or 0),
        )

    def commit(self, data: SeasonsSchema, external_path=None) -> None:
        with db.transaction() as c:
            c.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('active_season', ?)",
                (str(data.active_season),),
            )
            c.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('panel_channel_id', ?)",
                (str(int(data.panel_channel_id)),),
            )
            c.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('panel_message_id', ?)",
                (str(int(data.panel_message_id)),),
            )
            for sid, s in data.seasons.items():
                c.execute(
                    "INSERT OR REPLACE INTO seasons "
                    "(id, series, type, mode, stage, created_at, completed_at, "
                    "participant_role_id, champion, team_count) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        str(sid),
                        str(s.series),
                        str(s.type),
                        str(s.mode),
                        str(s.stage),
                        str(s.created_at),
                        str(s.completed_at),
                        int(s.participant_role_id),
                        str(s.champion),
                        int(s.team_count),
                    ),
                )

    @property
    def active_season(self) -> str:
        row = db.query_one("SELECT value FROM meta WHERE key = 'active_season'")
        return str(row["value"]) if row else "0"

    @property
    def series_length(self) -> int:
        return self.read().seasons[self.active_season].series.count

    @property
    def are_registrations_open(self) -> bool:
        data = self.read()
        if not int(data.active_season):
            return False
        season = data.seasons.get(data.active_season)
        return season is not None and season.stage == TournamentStage.REGISTRATION

    def create_season(self, schema: SeasonSchema) -> None:
        data = self.read()
        season_id = str(max([int(sid) for sid in data.seasons if sid.isdigit()], default=0) + 1)
        data.seasons[season_id] = schema
        data.active_season = season_id
        self.commit(data)
        (SEASONS_DIR / season_id).mkdir(parents=True, exist_ok=True)

    def get_season(self, season_id: str) -> SeasonSchema | None:
        row = db.query_one("SELECT * FROM seasons WHERE id = ?", (str(season_id),))
        if not row:
            return None
        return SeasonSchema.from_dict({
            "series": row["series"],
            "type": row["type"],
            "mode": row["mode"],
            "stage": row["stage"],
            "created_at": row["created_at"],
            "completed_at": row["completed_at"],
            "participant_role_id": row["participant_role_id"],
            "champion": row["champion"],
            "team_count": row["team_count"],
        })

    def update_season(self, season_id: str, season: SeasonSchema) -> None:
        db.execute(
            "INSERT OR REPLACE INTO seasons "
            "(id, series, type, mode, stage, created_at, completed_at, "
            "participant_role_id, champion, team_count) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                str(season_id),
                str(season.series),
                str(season.type),
                str(season.mode),
                str(season.stage),
                str(season.created_at),
                str(season.completed_at),
                int(season.participant_role_id),
                str(season.champion),
                int(season.team_count),
            ),
        )

    def cancel_season(self, season_id: str) -> bool:
        sid = str(season_id)
        with db.transaction() as c:
            row = c.execute("SELECT id FROM seasons WHERE id = ?", (sid,)).fetchone()
            if not row:
                return False
            c.execute(
                "UPDATE seasons SET stage = ? WHERE id = ?",
                (str(TournamentStage.CANCELLED), sid),
            )
            cur = c.execute("SELECT value FROM meta WHERE key = 'active_season'").fetchone()
            if cur and cur["value"] == sid:
                c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('active_season', '0')")
        return True

    def open_registrations(self) -> bool:
        sid = self.active_season
        if not int(sid):
            return False
        season = self.get_season(sid)
        if season is None or season.stage != TournamentStage.NONE:
            return False
        season.stage = TournamentStage.REGISTRATION
        self.update_season(sid, season)
        return True

    def close_registrations(self) -> bool:
        sid = self.active_season
        if not int(sid):
            return False
        season = self.get_season(sid)
        if season is None or season.stage != TournamentStage.REGISTRATION:
            return False
        season.stage = TournamentStage.NONE
        self.update_season(sid, season)
        return True

    def get_panel(self) -> tuple[int, int]:
        rows = db.query_all(
            "SELECT key, value FROM meta WHERE key IN ('panel_channel_id', 'panel_message_id')"
        )
        m = {r["key"]: int(r["value"] or 0) for r in rows}
        return m.get("panel_channel_id", 0), m.get("panel_message_id", 0)

    def set_panel(self, channel_id: int, message_id: int) -> None:
        with db.transaction() as c:
            c.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('panel_channel_id', ?)",
                (str(int(channel_id)),),
            )
            c.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('panel_message_id', ?)",
                (str(int(message_id)),),
            )

    def clear_panel(self) -> None:
        self.set_panel(0, 0)

    def sync_team_count(self, season_id: str) -> None:
        from tournament.registration import Registration

        try:
            reg = Registration(season_id).read()
            new_count = len(reg.teams)
        except Exception:
            return
        db.execute(
            "UPDATE seasons SET team_count = ? WHERE id = ? AND team_count != ?",
            (new_count, str(season_id), new_count),
        )


seasons = Seasons()
