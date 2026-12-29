"""balances team players by count and skill rating."""

import json

from bascenev1 import broadcastmessage, get_foreground_host_session
from bascenev1._dualteamsession import DualTeamSession

from tiers.storage import tier_storage, tiers_enabled


def _team_name(team) -> str:
    """returns a readable team name, for LangStr, Lstr, and plain str names."""
    name = team.name
    if isinstance(name, str):
        return name
    if hasattr(name, "evaluate"):
        return name.evaluate()
    if hasattr(name, "as_json"):
        try:
            return json.loads(name.as_json())["t"][1]
        except (KeyError, IndexError, TypeError, ValueError):
            pass
    return str(name)


def _rating(player) -> float:
    aid = player.get_account_id() if hasattr(player, "get_account_id") else ""
    return tier_storage.get_rating(aid, 1000.0)


def _avg_rating(players: list) -> float:
    if not players:
        return 1000.0
    return sum(_rating(p) for p in players) / len(players)


def _move(source, target, player=None, announce: bool = True) -> None:
    """moves a player from the source team to the target team."""
    if player is None:
        player = source.players.pop()
    else:
        source.players.remove(player)
    target.players.append(player)
    player.setdata(
        target,
        player.character,
        target.color,
        player.highlight,
        cloud_icon_json=player.get_icon_depiction_json(),
        name_depiction_json=player.get_name_depiction_json(),
    )
    icon_info = player.get_icon_info()
    player.set_icon_info(
        icon_info["texture"],
        icon_info["tint_texture"],
        target.color,
        player.highlight,
    )
    if announce:
        broadcastmessage(f"shifted {player.getname()} to {_team_name(target)}")


def _pick_best_move(source_players: list, target_players: list):
    """picks the player from source whose move minimizes post-move rating diff."""
    best_player = source_players[-1]
    best_diff = float("inf")
    s_sum = sum(_rating(p) for p in source_players)
    t_sum = sum(_rating(p) for p in target_players)
    s_len = len(source_players) - 1
    t_len = len(target_players) + 1
    for p in source_players:
        r = _rating(p)
        new_diff = abs((s_sum - r) / max(1, s_len) - (t_sum + r) / t_len)
        if new_diff < best_diff:
            best_diff = new_diff
            best_player = p
    return best_player


def check_team_balance() -> None:
    """balances teams by count and skill rating between rounds."""
    from tournament.session import TournamentSession

    session = get_foreground_host_session()
    # only dual-team sessions are balanced; tournament teams are fixed.
    if not isinstance(session, DualTeamSession) or isinstance(
        session, TournamentSession
    ):
        return

    teams = session.sessionteams
    if len(teams) != 2:
        return

    t0, t1 = teams[0], teams[1]
    diff = len(t0.players) - len(t1.players)

    if abs(diff) >= 2 and diff % 2 == 0:
        moves = abs(diff) // 2
        source, target = (t0, t1) if diff > 0 else (t1, t0)
        for _ in range(moves):
            pick = _pick_best_move(source.players, target.players)
            _move(source, target, pick)
        return

    # equal-ish teams with at least 2 per side: rebalance if skill gap is large
    if tiers_enabled() and len(t0.players) >= 2 and len(t1.players) >= 2:
        avg0 = _avg_rating(t0.players)
        avg1 = _avg_rating(t1.players)
        cur_gap = abs(avg0 - avg1)
        if cur_gap <= 150.0:
            return

        sum0 = sum(_rating(p) for p in t0.players)
        sum1 = sum(_rating(p) for p in t1.players)
        n0, n1 = len(t0.players), len(t1.players)

        best_pair = None
        best_gap = cur_gap
        for p0 in t0.players:
            r0 = _rating(p0)
            for p1 in t1.players:
                r1 = _rating(p1)
                new_gap = abs((sum0 - r0 + r1) / n0 - (sum1 - r1 + r0) / n1)
                if new_gap < best_gap:
                    best_gap = new_gap
                    best_pair = (p0, p1)

        if best_pair and best_gap <= cur_gap * 0.65 and (cur_gap - best_gap) >= 60.0:
            p0, p1 = best_pair
            _move(t0, t1, p0, announce=False)
            _move(t1, t0, p1, announce=False)
            broadcastmessage(
                f"balanced teams: swapped {p0.getname()} and {p1.getname()}"
            )
