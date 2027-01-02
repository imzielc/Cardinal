"""waitlist.py — queued teams for a season, backed by SQLite WAL `waitlist` table."""

from __future__ import annotations

import json
import time

from server.db import db
from tournament.schema import WaitlistEntrySchema, WaitlistSchema


class Waitlist:
    """queued teams for a season, ordered by when they were added."""

    def __init__(self, season_id: str) -> None:
        self.season_id = str(season_id)
        self.bootstrap()

    def bootstrap(self) -> None:
        db.init()

    def read(self) -> WaitlistSchema:
        rows = db.query_all(
            "SELECT captain_discord_id, team_name, invited_member_ids_json, added_at "
            "FROM waitlist WHERE season_id = ? ORDER BY id ASC",
            (self.season_id,),
        )
        entries = []
        for r in rows:
            try:
                invited = json.loads(r["invited_member_ids_json"])
            except json.JSONDecodeError:
                invited = []
            entries.append(
                WaitlistEntrySchema(
                    captain_discord_id=r["captain_discord_id"],
                    team_name=r["team_name"],
                    invited_member_ids=[str(m) for m in invited],
                    added_at=r["added_at"],
                )
            )
        return WaitlistSchema(entries=entries)

    def commit(self, data: WaitlistSchema) -> None:
        with db.transaction() as c:
            c.execute("DELETE FROM waitlist WHERE season_id = ?", (self.season_id,))
            for e in data.entries:
                c.execute(
                    "INSERT INTO waitlist "
                    "(season_id, captain_discord_id, team_name, invited_member_ids_json, added_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        self.season_id,
                        str(e.captain_discord_id),
                        str(e.team_name),
                        json.dumps([str(m) for m in e.invited_member_ids]),
                        float(e.added_at),
                    ),
                )

    def __len__(self) -> int:
        row = db.query_one(
            "SELECT COUNT(*) AS c FROM waitlist WHERE season_id = ?",
            (self.season_id,),
        )
        return int(row["c"]) if row else 0

    def is_waitlisted(self, captain_discord_id: str) -> bool:
        row = db.query_one(
            "SELECT 1 FROM waitlist WHERE season_id = ? AND captain_discord_id = ?",
            (self.season_id, str(captain_discord_id)),
        )
        return row is not None

    def position_of(self, captain_discord_id: str) -> int | None:
        captain_discord_id = str(captain_discord_id)
        for idx, entry in enumerate(self.read().entries, start=1):
            if entry.captain_discord_id == captain_discord_id:
                return idx
        return None

    def add(self, captain_discord_id: str, team_name: str, invited_member_ids: list) -> bool:
        captain_discord_id = str(captain_discord_id)
        if self.is_waitlisted(captain_discord_id):
            return False
        db.execute(
            "INSERT INTO waitlist "
            "(season_id, captain_discord_id, team_name, invited_member_ids_json, added_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                self.season_id,
                captain_discord_id,
                team_name,
                json.dumps([str(m) for m in invited_member_ids]),
                time.time(),
            ),
        )
        return True

    def remove(self, captain_discord_id: str) -> bool:
        cur = db.execute(
            "DELETE FROM waitlist WHERE season_id = ? AND captain_discord_id = ?",
            (self.season_id, str(captain_discord_id)),
        )
        return cur.rowcount > 0

    def add_strict(
        self, captain_discord_id: str, team_name: str, invited_member_ids: list
    ) -> tuple[bool, str, WaitlistEntrySchema | None]:
        from tournament.link import link
        from tournament.registration import Registration, _season_team_size

        captain_discord_id = str(captain_discord_id)
        invited = [str(m) for m in invited_member_ids]
        team_name = team_name.strip()
        if not team_name:
            return False, "Team name cannot be empty.", None
        if captain_discord_id in invited or len(set(invited)) != len(invited):
            return False, "Duplicate or invalid member list.", None

        expected = _season_team_size(self.season_id)
        if expected and len(invited) + 1 != expected:
            return False, f"Team size must be {expected}.", None

        everyone = [captain_discord_id] + invited
        reg = Registration(self.season_id)
        reg_db = reg.read()
        if team_name in reg_db.teams:
            return False, "A team with that name already exists.", None

        existing = self.read()
        if any(e.team_name.lower() == team_name.lower() for e in existing.entries):
            return False, "That team name is already waitlisted.", None

        queued_ids = set()
        for e in existing.entries:
            queued_ids.add(e.captain_discord_id)
            queued_ids.update(e.invited_member_ids)

        for did in everyone:
            aid = link.account_of(did)
            if not aid:
                return False, f"User {did} must link their BombSquad account first.", None
            if reg.is_registered(did) or reg.is_registered(aid):
                return False, f"User {did} is already in a team.", None
            if did in queued_ids:
                return False, f"User {did} is already on the waitlist.", None

        entry = WaitlistEntrySchema(
            captain_discord_id=captain_discord_id,
            team_name=team_name,
            invited_member_ids=invited,
            added_at=time.time(),
        )
        db.execute(
            "INSERT INTO waitlist "
            "(season_id, captain_discord_id, team_name, invited_member_ids_json, added_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                self.season_id,
                entry.captain_discord_id,
                entry.team_name,
                json.dumps(entry.invited_member_ids),
                entry.added_at,
            ),
        )
        return True, "Added to waitlist.", entry

    def entry_of(self, discord_id: str) -> tuple[WaitlistEntrySchema | None, int | None]:
        discord_id = str(discord_id)
        for idx, entry in enumerate(self.read().entries, start=1):
            if entry.captain_discord_id == discord_id or discord_id in entry.invited_member_ids:
                return entry, idx
        return None, None

    def clear(self) -> int:
        cur = db.execute("DELETE FROM waitlist WHERE season_id = ?", (self.season_id,))
        return int(cur.rowcount or 0)

    def pop_next(self) -> WaitlistEntrySchema | None:
        with db.transaction() as c:
            row = c.execute(
                "SELECT id, captain_discord_id, team_name, invited_member_ids_json, added_at "
                "FROM waitlist WHERE season_id = ? ORDER BY id ASC LIMIT 1",
                (self.season_id,),
            ).fetchone()
            if row is None:
                return None
            c.execute("DELETE FROM waitlist WHERE id = ?", (row["id"],))
        try:
            invited = json.loads(row["invited_member_ids_json"])
        except json.JSONDecodeError:
            invited = []
        return WaitlistEntrySchema(
            captain_discord_id=row["captain_discord_id"],
            team_name=row["team_name"],
            invited_member_ids=[str(m) for m in invited],
            added_at=row["added_at"],
        )
