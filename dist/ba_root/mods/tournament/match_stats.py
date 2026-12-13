"""per-series combat and objective box score + MVP for tournament matches."""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass
class BoxScoreEntry:
    account_id: str = ""
    name: str = ""
    team: str = ""
    kills: int = 0
    deaths: int = 0
    punch_kos: int = 0
    throw_kos: int = 0
    multi_kills: int = 0
    objectives: int = 0
    clutches: int = 0
    score: float = 0.0

    def compute_score(self) -> float:
        self.score = round(
            self.kills * 2.0
            + self.punch_kos * 0.8
            + self.throw_kos * 1.0
            + self.multi_kills * 1.5
            + self.objectives * 2.0
            + self.clutches * 3.0
            - self.deaths * 0.5,
            1,
        )
        return self.score


class MatchStatsTracker:
    """zero-polling series accumulator for tournament matches."""

    def __init__(self) -> None:
        self.active: bool = False
        self.match_key: str = ""
        self.entries: dict[str, BoxScoreEntry] = {}
        self._last_hit: dict[str, tuple[str, str]] = {}
        self._round_multi: dict[str, int] = {}
        self._clutch_candidates: dict[int, str] = {}

    def begin_match(self, match_key: str) -> None:
        self.active = True
        self.match_key = match_key
        self.entries.clear()
        self._last_hit.clear()
        self._round_multi.clear()
        self._clutch_candidates.clear()

    def reset(self) -> None:
        self.active = False
        self.match_key = ""
        self.entries.clear()
        self._last_hit.clear()
        self._round_multi.clear()
        self._clutch_candidates.clear()

    def on_round_begin(self, activity) -> None:
        if not self.active:
            return
        self._last_hit.clear()
        self._round_multi.clear()
        self._clutch_candidates.clear()
        for player in getattr(activity, "players", []):
            self._ensure(player)

    def _ensure(self, player) -> BoxScoreEntry | None:
        sp = getattr(player, "sessionplayer", None)
        if not sp:
            return None
        try:
            aid = sp.get_account_id()
        except Exception:
            return None
        if not aid:
            return None
        entry = self.entries.get(aid)
        if entry is None:
            team_obj = getattr(player, "team", None)
            entry = BoxScoreEntry(
                account_id=aid,
                name=sp.getname(full=False),
                team=getattr(team_obj, "name", "") or "",
            )
            self.entries[aid] = entry
        return entry

    def on_hit(self, victim_aid: str, attacker_aid: str, hit_type: str, same_team: bool) -> None:
        if not self.active or same_team or not victim_aid or not attacker_aid:
            return
        self._last_hit[victim_aid] = (attacker_aid, hit_type)

    def on_objective(self, player) -> None:
        if not self.active:
            return
        entry = self._ensure(player)
        if entry is not None:
            entry.objectives += 1

    def on_player_died(self, victim, killer, killed: bool, activity) -> None:
        if not self.active or not victim or not killed:
            return
        v_entry = self._ensure(victim)
        if v_entry is None:
            return
        v_entry.deaths += 1

        k_entry = self._ensure(killer) if killer and killer is not victim else None
        if k_entry is not None:
            v_team = getattr(victim, "team", None)
            k_team = getattr(killer, "team", None)
            if v_team is not k_team:
                k_entry.kills += 1
                self._round_multi[k_entry.account_id] = (
                    self._round_multi.get(k_entry.account_id, 0) + 1
                )
                if self._round_multi[k_entry.account_id] == 2:
                    k_entry.multi_kills += 1
                hit_src, hit_type = self._last_hit.get(v_entry.account_id, ("", ""))
                if hit_src == k_entry.account_id:
                    if hit_type == "punch":
                        k_entry.punch_kos += 1
                    elif hit_type in ("impact", "fall", "grab"):
                        k_entry.throw_kos += 1

        # track last-alive clutch candidate per team
        v_team = getattr(victim, "team", None)
        if v_team is not None:
            alive = [
                p
                for p in getattr(v_team, "players", [])
                if p is not victim and getattr(p, "is_alive", lambda: False)()
            ]
            if len(alive) == 1:
                c_entry = self._ensure(alive[0])
                if c_entry is not None:
                    self._clutch_candidates[v_team.id] = c_entry.account_id

    def on_round_end(self, results) -> None:
        if not self.active or results is None:
            return
        try:
            winnergroups = results.winnergroups
            if len(winnergroups) >= 2:
                winner_team = winnergroups[0].teams[0]
                aid = self._clutch_candidates.get(winner_team.id)
                if aid and aid in self.entries:
                    self.entries[aid].clutches += 1
        except Exception:
            pass

    def finalize(self) -> tuple[str, list[dict]]:
        """returns (mvp_name, sorted_box_score) and resets tracker."""
        ranked = sorted(
            self.entries.values(),
            key=lambda e: (e.compute_score(), e.kills, -e.deaths),
            reverse=True,
        )
        mvp = ranked[0].name if ranked else ""
        box = [asdict(e) for e in ranked]
        self.reset()
        return mvp, box


match_stats = MatchStatsTracker()
