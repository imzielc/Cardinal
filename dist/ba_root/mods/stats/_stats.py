"""stats storage backed by SQLite WAL `stats` table."""

from __future__ import annotations

from pathlib import Path

from server.db import db
from tournament.storage import SEASONS_DIR


def _scope_for_path(external_path: Path | None) -> str:
    if external_path is None:
        return "casual"
    p = Path(external_path)
    if p.name == "stats.json" and p.parent.name.isdigit():
        return p.parent.name
    return p.stem or "casual"


class Stats:
    """stats storage class."""

    def __init__(self) -> None:
        self.tournament_path: Path = SEASONS_DIR
        self.top: list[str] = []

    def bootstrap(self) -> None:
        """ensures the stats table exists."""
        db.init()

    def read(self, external_path: Path | None = None) -> dict[str, dict]:
        scope = _scope_for_path(external_path)
        rows = db.query_all(
            "SELECT account_id, name, score, kills, deaths, games, rank "
            "FROM stats WHERE scope = ? ORDER BY rank ASC",
            (scope,),
        )
        return {
            r["account_id"]: {
                "name": r["name"],
                "score": r["score"],
                "kills": r["kills"],
                "deaths": r["deaths"],
                "games": r["games"],
                "rank": r["rank"],
            }
            for r in rows
        }

    def commit(self, data: dict, external_path: Path | None = None) -> None:
        scope = _scope_for_path(external_path)
        with db.transaction() as c:
            c.execute("DELETE FROM stats WHERE scope = ?", (scope,))
            for aid, st in data.items():
                c.execute(
                    "INSERT INTO stats (scope, account_id, name, score, kills, deaths, games, rank) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        scope,
                        str(aid),
                        str(st.get("name") or ""),
                        int(st.get("score") or 0),
                        int(st.get("kills") or 0),
                        int(st.get("deaths") or 0),
                        int(st.get("games") or 0),
                        int(st.get("rank") or 0),
                    ),
                )

    def get(self, account_id: str) -> dict[str, int] | None:
        """returns the casual stats of the account."""
        row = db.query_one(
            "SELECT name, score, kills, deaths, games, rank FROM stats "
            "WHERE scope = 'casual' AND account_id = ?",
            (str(account_id),),
        )
        if row is None:
            return None
        return {
            "name": row["name"],
            "score": row["score"],
            "kills": row["kills"],
            "deaths": row["deaths"],
            "games": row["games"],
            "rank": row["rank"],
        }

    def sort(self, tournament: bool = False) -> None:
        """sorts the stats in descending order."""
        if tournament:
            raw = self.read(external_path=self.tournament_path)
        else:
            self.top.clear()
            raw = self.read()
        sorted_raw = sorted(
            raw.items(),
            key=lambda item: (
                item[1]["score"],
                item[1]["kills"],
                -item[1]["deaths"],
                item[1]["games"],
            ),
            reverse=True,
        )
        sorted_stats = {}
        for rank, (account_id, data) in enumerate(sorted_raw, start=1):
            if rank <= 3 and not tournament:
                self.top.append(data["name"])
            data = dict(data)
            data["rank"] = rank
            sorted_stats[account_id] = data

        if tournament:
            self.commit(sorted_stats, external_path=self.tournament_path)
        else:
            self.commit(sorted_stats)

    def leaderboard(self, owner) -> None:
        """leaderboard for top rankers."""
        import bascenev1

        y_pos = -80
        for rank, name in enumerate(self.top, start=1):
            self.image = bascenev1.newnode(
                "image",
                owner=owner,
                attrs={
                    "scale": (300, 30),
                    "texture": bascenev1.gettexture("uiAtlas2"),
                    "position": (0, y_pos),
                    "attach": "topRight",
                    "opacity": 0.5,
                    "color": (0.7, 0.3, 0),
                },
            )
            self.text = bascenev1.newnode(
                "text",
                owner=owner,
                attrs={
                    "text": f"#{rank} " + name[:10] + "..",
                    "flatness": 1.0,
                    "h_align": "left",
                    "h_attach": "right",
                    "v_attach": "top",
                    "v_align": "center",
                    "position": (-140, y_pos),
                    "scale": 0.7,
                    "color": (0.7, 0.4, 0.3),
                },
            )
            y_pos -= 35


stats = Stats()
