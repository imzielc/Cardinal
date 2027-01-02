"""storage for permanent-swap community votes backed by SQLite WAL `votes` table."""

from __future__ import annotations

import json
import time

from server.db import db
from tournament.schema import SwapVoteSchema, VotesSchema


def _row_to_vote(row) -> SwapVoteSchema:
    try:
        votes_map = json.loads(row["votes_json"])
    except json.JSONDecodeError:
        votes_map = {}
    return SwapVoteSchema(
        id=row["id"],
        team_id=row["team_id"],
        out_discord_id=row["out_discord_id"],
        in_discord_id=row["in_discord_id"],
        in_account_id=row["in_account_id"],
        requested_by=row["requested_by"],
        reason=row["reason"],
        created_at=row["created_at"],
        closes_at=row["closes_at"],
        votes=votes_map,
        state=row["state"],
        message_id=row["message_id"],
        channel_id=row["channel_id"],
    )


class Votes:
    def __init__(self, season_id: str) -> None:
        self.season_id = str(season_id)

    def read(self) -> VotesSchema:
        rows = db.query_all(
            "SELECT * FROM votes WHERE season_id = ?", (self.season_id,)
        )
        votes_map = {r["id"]: _row_to_vote(r) for r in rows}
        max_num = 0
        for vid in votes_map:
            if vid.startswith("vote-") and vid[5:].isdigit():
                max_num = max(max_num, int(vid[5:]))
        return VotesSchema(votes=votes_map, next_id=max_num + 1)

    def commit(self, data: VotesSchema) -> None:
        with db.transaction() as c:
            c.execute("DELETE FROM votes WHERE season_id = ?", (self.season_id,))
            for v in data.votes.values():
                c.execute(
                    "INSERT INTO votes "
                    "(season_id, id, team_id, out_discord_id, in_discord_id, in_account_id, "
                    "requested_by, reason, created_at, closes_at, votes_json, state, message_id, channel_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        self.season_id,
                        v.id,
                        v.team_id,
                        v.out_discord_id,
                        v.in_discord_id,
                        v.in_account_id,
                        v.requested_by,
                        v.reason,
                        v.created_at,
                        v.closes_at,
                        json.dumps(v.votes),
                        v.state,
                        v.message_id,
                        v.channel_id,
                    ),
                )

    def open(
        self,
        team_id: str,
        out_discord_id: str,
        in_discord_id: str,
        in_account_id: str,
        requested_by: str,
        reason: str,
        duration_seconds: float,
    ) -> SwapVoteSchema:
        now = time.time()
        with db.transaction() as c:
            rows = c.execute(
                "SELECT id FROM votes WHERE season_id = ?", (self.season_id,)
            ).fetchall()
            max_num = 0
            for r in rows:
                vid = r["id"]
                if vid.startswith("vote-") and vid[5:].isdigit():
                    max_num = max(max_num, int(vid[5:]))
            vote_id = f"vote-{max_num + 1}"
            vote = SwapVoteSchema(
                id=vote_id,
                team_id=team_id,
                out_discord_id=out_discord_id,
                in_discord_id=in_discord_id,
                in_account_id=in_account_id,
                requested_by=requested_by,
                reason=reason,
                created_at=now,
                closes_at=now + duration_seconds,
            )
            c.execute(
                "INSERT INTO votes "
                "(season_id, id, team_id, out_discord_id, in_discord_id, in_account_id, "
                "requested_by, reason, created_at, closes_at, votes_json, state, message_id, channel_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    self.season_id,
                    vote.id,
                    vote.team_id,
                    vote.out_discord_id,
                    vote.in_discord_id,
                    vote.in_account_id,
                    vote.requested_by,
                    vote.reason,
                    vote.created_at,
                    vote.closes_at,
                    "{}",
                    vote.state,
                    0,
                    0,
                ),
            )
        return vote

    def get(self, vote_id: str) -> SwapVoteSchema | None:
        row = db.query_one(
            "SELECT * FROM votes WHERE season_id = ? AND id = ?",
            (self.season_id, vote_id),
        )
        return _row_to_vote(row) if row else None

    def cast(self, vote_id: str, voter_discord_id: str, choice: str) -> SwapVoteSchema | None:
        if choice not in ("yes", "no"):
            return None
        with db.transaction() as c:
            row = c.execute(
                "SELECT * FROM votes WHERE season_id = ? AND id = ?",
                (self.season_id, vote_id),
            ).fetchone()
            if not row or row["state"] != "OPEN":
                return None
            vote = _row_to_vote(row)
            vote.votes[str(voter_discord_id)] = choice
            c.execute(
                "UPDATE votes SET votes_json = ? WHERE season_id = ? AND id = ?",
                (json.dumps(vote.votes), self.season_id, vote_id),
            )
            return vote

    def close(self, vote_id: str) -> SwapVoteSchema | None:
        with db.transaction() as c:
            row = c.execute(
                "SELECT * FROM votes WHERE season_id = ? AND id = ?",
                (self.season_id, vote_id),
            ).fetchone()
            if not row or row["state"] != "OPEN":
                return None
            vote = _row_to_vote(row)
            yes = sum(1 for v in vote.votes.values() if v == "yes")
            no = sum(1 for v in vote.votes.values() if v == "no")
            vote.state = "FAILED" if (yes + no < 3 or yes <= no) else "PASSED"
            c.execute(
                "UPDATE votes SET state = ? WHERE season_id = ? AND id = ?",
                (vote.state, self.season_id, vote_id),
            )
            return vote

    def set_message(self, vote_id: str, message_id: int, channel_id: int) -> None:
        db.execute(
            "UPDATE votes SET message_id = ?, channel_id = ? WHERE season_id = ? AND id = ?",
            (int(message_id), int(channel_id), self.season_id, vote_id),
        )

    def open_votes(self) -> list[SwapVoteSchema]:
        rows = db.query_all(
            "SELECT * FROM votes WHERE season_id = ? AND state = 'OPEN'",
            (self.season_id,),
        )
        return [_row_to_vote(r) for r in rows]

    def cooldown_remaining(
        self, team_id: str, discord_ids: list[str], window_seconds: float
    ) -> float:
        if window_seconds <= 0:
            return 0.0
        wanted = {str(d) for d in discord_ids}
        latest = 0.0
        for vote in self.read().votes.values():
            involved = wanted & {vote.out_discord_id, vote.in_discord_id}
            if vote.team_id == team_id or involved:
                latest = max(latest, vote.created_at)
        if not latest:
            return 0.0
        return max(0.0, latest + window_seconds - time.time())
