"""in-memory per-round skill event accumulator (zero disk I/O, zero polling)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class RoundPlayerEvents:
    kills: int = 0
    deaths: int = 0
    betrayals: int = 0
    punch_kos: int = 0
    throw_kos: int = 0
    multi_kills: int = 0
    first_blood: bool = False
    objectives: int = 0
    assists: int = 0
    clutches: int = 0
    abandoned: bool = False
    joined_at: float = 0.0
    name: str = ""
    tag: str = ""


class RoundTracker:
    """collects combat, objective, and clutch events for the current round."""

    def __init__(self) -> None:
        self.active: bool = False
        self.round_started_at: float = 0.0
        self.first_blood_awarded: bool = False
        self.events: dict[str, RoundPlayerEvents] = {}
        self.winner_team_id: int | None = None
        self.is_draw: bool = False
        self.ffa_ranks: dict[str, int] = {}  # account_id -> 0-based rank
        self.team_map: dict[str, int] = {}   # account_id -> sessionteam.id
        # recent hits: victim_account_id -> (attacker_account_id, hit_type, timestamp)
        self._recent_hits: dict[str, tuple[str, str, float]] = {}
        # previous attacker for assist credit: victim_account_id -> (attacker_account_id, timestamp)
        self._assist_candidates: dict[str, tuple[str, float]] = {}

    def reset(self, activity=None) -> None:
        self.active = activity is not None
        self.round_started_at = time.time()
        self.first_blood_awarded = False
        self.events.clear()
        self.winner_team_id = None
        self.is_draw = False
        self.ffa_ranks.clear()
        self.team_map.clear()
        self._recent_hits.clear()
        self._assist_candidates.clear()
        if activity is not None:
            now = self.round_started_at
            for player in getattr(activity, "players", []):
                self._register_player(player, now)

    def _register_player(self, player, now: float) -> str | None:
        sp = getattr(player, "sessionplayer", None)
        if not sp:
            return None
        aid = sp.get_account_id()
        if not aid:
            return None
        ev = self.events.get(aid)
        if ev is None:
            tag = ""
            try:
                import bascenev1

                cid = sp.inputdevice.client_id
                for entry in bascenev1.get_game_roster():
                    if entry.get("client_id") == cid:
                        tag = str(entry.get("display_string") or "")
                        break
            except Exception:
                pass
            ev = RoundPlayerEvents(joined_at=now, name=sp.getname(True, True), tag=tag)
            self.events[aid] = ev
        st = getattr(sp, "sessionteam", None)
        if st is not None:
            self.team_map[aid] = st.id
        return aid

    def _ensure(self, account_id: str, name: str = "") -> RoundPlayerEvents:
        ev = self.events.get(account_id)
        if ev is None:
            ev = RoundPlayerEvents(joined_at=time.time(), name=name)
            self.events[account_id] = ev
        elif name and not ev.name:
            ev.name = name
        return ev

    def on_hit(
        self,
        victim_aid: str,
        attacker_aid: str,
        hit_type: str,
        same_team: bool,
    ) -> None:
        if not self.active or not victim_aid or not attacker_aid:
            return
        if victim_aid == attacker_aid or same_team:
            return
        now = time.time()
        prev = self._recent_hits.get(victim_aid)
        if prev and prev[0] != attacker_aid:
            self._assist_candidates[victim_aid] = (prev[0], prev[2])
        self._recent_hits[victim_aid] = (attacker_aid, hit_type, now)

    def on_player_died(
        self,
        victim,
        killer,
        killed: bool,
        how_value: str,
        activity=None,
    ) -> None:
        if not self.active:
            return
        v_sp = getattr(victim, "sessionplayer", None)
        if not v_sp:
            return
        v_aid = v_sp.get_account_id()
        if not v_aid:
            return
        v_ev = self._ensure(v_aid, v_sp.getname(True, True))
        if killed:
            v_ev.deaths += 1

        now = time.time()

        # grab-and-throw KO (edge throw)
        held_by = getattr(getattr(victim, "actor", None), "last_player_held_by", None)
        is_edge_death = how_value in ("out_of_bounds", "fall")

        k_sp = getattr(killer, "sessionplayer", None) if killer else None
        k_aid = k_sp.get_account_id() if k_sp else ""

        # suicides carry no penalty
        if killer is victim or (k_aid and k_aid == v_aid):
            return

        # betrayal / teamkill
        if killer is not None and killer.team is victim.team:
            if k_aid:
                self._ensure(k_aid, k_sp.getname(True, True)).betrayals += 1
            return

        # valid enemy kill
        if killer is not None and k_aid:
            k_ev = self._ensure(k_aid, k_sp.getname(True, True))
            k_ev.kills += 1

            if not self.first_blood_awarded:
                self.first_blood_awarded = True
                k_ev.first_blood = True

            # punch KO check
            recent = self._recent_hits.get(v_aid)
            if recent and recent[0] == k_aid and (now - recent[2]) <= 4.0:
                if recent[1] == "punch":
                    k_ev.punch_kos += 1

            # edge-throw KO check
            if is_edge_death and held_by is killer:
                k_ev.throw_kos += 1

            # assist credit (another enemy hit victim within 5s)
            cand = self._assist_candidates.get(v_aid)
            if cand and cand[0] != k_aid and (now - cand[1]) <= 5.0:
                self._ensure(cand[0]).assists += 1

            # clutch kill check: killer is sole living member of team vs >= 2 living enemies
            if activity is not None:
                self._check_clutch(killer, activity, k_ev)

        elif is_edge_death and held_by and held_by.team is not victim.team:
            # edge throw where killer wasn't attributed by engine
            try:
                h_sp = held_by.sessionplayer
            except Exception:
                h_sp = None
            if h_sp:
                h_aid = h_sp.get_account_id()
                if h_aid:
                    h_ev = self._ensure(h_aid, h_sp.getname(True, True))
                    h_ev.kills += 1
                    h_ev.throw_kos += 1
                    if not self.first_blood_awarded:
                        self.first_blood_awarded = True
                        h_ev.first_blood = True

    def _check_clutch(self, player, activity, ev: RoundPlayerEvents) -> None:
        team = getattr(player, "team", None)
        if team is None:
            return
        alive_mates = sum(1 for p in team.players if p.is_alive())
        if alive_mates != 1:
            return
        alive_enemies = sum(
            1
            for p in getattr(activity, "players", [])
            if p.team is not team and p.is_alive()
        )
        if alive_enemies >= 2:
            ev.clutches += 1

    def on_objective_score(self, player) -> None:
        if not self.active or not player:
            return
        sp = getattr(player, "sessionplayer", None)
        if not sp:
            return
        aid = sp.get_account_id()
        if aid:
            self._ensure(aid, sp.getname(True, True)).objectives += 1

    def on_multi_kill(self, player) -> None:
        if not self.active or not player:
            return
        sp = getattr(player, "sessionplayer", None)
        if not sp:
            return
        aid = sp.get_account_id()
        if aid:
            self._ensure(aid, sp.getname(True, True)).multi_kills += 1

    def on_player_leave(self, account_id: str) -> None:
        if not self.active or not account_id:
            return
        if account_id in self.events:
            self.events[account_id].abandoned = True

    def set_outcome(self, activity, results) -> None:
        if not self.active or results is None:
            return
        try:
            groups = results.winnergroups
        except Exception:
            return
        if not groups:
            return

        # check for tie/draw
        if len(groups) < 2 and len(getattr(activity, "teams", [])) >= 2:
            self.is_draw = True
            return

        # record team winner or FFA rank order
        win_team = results.winning_sessionteam
        if win_team is not None:
            self.winner_team_id = win_team.id
            # check if winning team won while clutching
            for p in getattr(win_team, "players", []):
                aid = p.get_account_id()
                if aid and aid in self.events:
                    act_p = getattr(p, "activityplayer", None)
                    if act_p and act_p.is_alive():
                        alive_mates = sum(
                            1
                            for m in getattr(act_p.team, "players", [])
                            if m.is_alive()
                        )
                        if alive_mates == 1 and len(getattr(win_team, "players", [])) >= 2:
                            self.events[aid].clutches += 1

        for rank_idx, group in enumerate(groups):
            for st in group.teams:
                for sp in getattr(st, "players", []):
                    aid = sp.get_account_id()
                    if aid:
                        self.ffa_ranks[aid] = rank_idx


tracker = RoundTracker()
