"""waitlist.py — queued teams for a season, waiting for a slot to open up.

a slot opens when a registered team expires or is dissolved before the
tournament starts. the bot promotes the oldest queued entry into a real
team automatically (see Registration.promote_from_waitlist + the bot's
announce_waitlist_promotion).
"""

from __future__ import annotations

import time

from server.storage import Storage
from tournament.schema import WaitlistEntrySchema, WaitlistSchema
from tournament.storage import SEASONS_DIR


class Waitlist(Storage):
    """queued teams for a season, ordered by when they were added."""

    def __init__(self, season_id: str) -> None:
        self.season_id = season_id
        super().__init__("waitlist.json", SEASONS_DIR / season_id)
        self.bootstrap()

    def bootstrap(self) -> None:
        if not self.path.exists():
            self.commit(WaitlistSchema())

    def read(self) -> WaitlistSchema:
        return WaitlistSchema.from_dict(super().read())

    def commit(self, data: WaitlistSchema) -> None:
        super().commit(data.to_dict())

    def __len__(self) -> int:
        return len(self.read().entries)

    def is_waitlisted(self, captain_discord_id: str) -> bool:
        captain_discord_id = str(captain_discord_id)
        return any(
            e.captain_discord_id == captain_discord_id
            for e in self.read().entries
        )

    def position_of(self, captain_discord_id: str) -> int | None:
        captain_discord_id = str(captain_discord_id)
        for idx, entry in enumerate(self.read().entries, start=1):
            if entry.captain_discord_id == captain_discord_id:
                return idx
        return None

    def add(self, captain_discord_id: str, team_name: str, invited_member_ids: list) -> bool:
        """appends an entry. returns False if the captain is already queued."""
        captain_discord_id = str(captain_discord_id)
        db = self.read()
        if any(e.captain_discord_id == captain_discord_id for e in db.entries):
            return False
        db.entries.append(WaitlistEntrySchema(
            captain_discord_id=captain_discord_id,
            team_name=team_name,
            invited_member_ids=[str(m) for m in invited_member_ids],
            added_at=time.time(),
        ))
        self.commit(db)
        return True

    def remove(self, captain_discord_id: str) -> bool:
        captain_discord_id = str(captain_discord_id)
        db = self.read()
        before = len(db.entries)
        db.entries = [e for e in db.entries if e.captain_discord_id != captain_discord_id]
        if len(db.entries) == before:
            return False
        self.commit(db)
        return True

    def add_strict(
        self, captain_discord_id: str, team_name: str, invited_member_ids: list
    ) -> tuple[bool, str, WaitlistEntrySchema | None]:
        """validates links, uniqueness, size, and existing registrations before queueing."""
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

        db = self.read()
        if any(e.team_name.lower() == team_name.lower() for e in db.entries):
            return False, "That team name is already waitlisted.", None

        queued_ids = set()
        for e in db.entries:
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
        db.entries.append(entry)
        self.commit(db)
        return True, "Added to waitlist.", entry

    def entry_of(self, discord_id: str) -> tuple[WaitlistEntrySchema | None, int | None]:
        """returns (entry, 1-based position) for a captain or invited member."""
        discord_id = str(discord_id)
        for idx, entry in enumerate(self.read().entries, start=1):
            if entry.captain_discord_id == discord_id or discord_id in entry.invited_member_ids:
                return entry, idx
        return None, None

    def clear(self) -> int:
        db = self.read()
        count = len(db.entries)
        if count:
            db.entries = []
            self.commit(db)
        return count

    def pop_next(self) -> WaitlistEntrySchema | None:
        """removes and returns the oldest queued entry, or None when empty."""
        db = self.read()
        if not db.entries:
            return None
        entry = db.entries.pop(0)
        self.commit(db)
        return entry