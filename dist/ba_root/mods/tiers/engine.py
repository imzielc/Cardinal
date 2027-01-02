"""rating math, placement calibration, tier transitions, archetypes, and async commit."""

from __future__ import annotations

import copy
import threading
import time

import babase
import bascenev1

from tiers.schema import (
    S_TIER_MIN_RATING,
    S_TIER_TOP_PERCENT,
    TIER_COLORS,
    TIER_ORDER,
    Archetype,
    PlayerTierSchema,
    Tier,
    s_tier_cutoff as _s_tier_cutoff,
)
from tiers.storage import tier_storage, tiers_enabled
from tiers.tracker import RoundPlayerEvents, tracker

MIN_PLAYERS_TO_RATE = 3
PLACEMENT_GAMES = 5
HYSTERESIS = 45.0
STREAK_THRESHOLD = 3


def _compute_tier(rating: float, current_tier: Tier, games_played: int, s_cutoff: float) -> Tier:
    if games_played < PLACEMENT_GAMES:
        return Tier.U

    # placement cap: after calibration, cap initial placement at B
    if current_tier == Tier.U and games_played == PLACEMENT_GAMES:
        if rating >= 1200.0:
            return Tier.B
        if rating >= 900.0:
            return Tier.C
        return Tier.D

    # hysteresis prevents flip-flopping at tier boundaries
    s_thresh = max(S_TIER_MIN_RATING, s_cutoff)
    if current_tier == Tier.S:
        if rating >= s_thresh - HYSTERESIS:
            return Tier.S
    elif rating >= s_thresh:
        return Tier.S

    if current_tier == Tier.A and rating >= 1500.0 - HYSTERESIS:
        return Tier.A
    if rating >= 1500.0:
        return Tier.A

    if current_tier == Tier.B and rating >= 1200.0 - HYSTERESIS:
        return Tier.B
    if rating >= 1200.0:
        return Tier.B

    if current_tier == Tier.C and rating >= 900.0 - HYSTERESIS:
        return Tier.C
    if rating >= 900.0:
        return Tier.C

    return Tier.D


def _compute_archetype(p: PlayerTierSchema) -> str:
    if p.games_played < PLACEMENT_GAMES:
        return Archetype.ALL_ROUNDER
    scores = {
        Archetype.BRAWLER: p.punch_kos * 2.5 + p.throw_kos * 3.0,
        Archetype.DEMOLITIONIST: p.multi_kills * 3.0 + max(0, p.kills - p.punch_kos - p.throw_kos) * 2.0,
        Archetype.CLUTCH: p.clutches * 4.0,
        Archetype.PLAYMAKER: p.objectives * 3.0 + p.assists * 2.0,
    }
    best_arch, best_val = max(scores.items(), key=lambda kv: kv[1])
    if best_val < 3.0:
        return Archetype.ALL_ROUNDER
    vals = sorted(scores.values(), reverse=True)
    if len(vals) > 1 and vals[0] - vals[1] < 2.0:
        return Archetype.ALL_ROUNDER
    return best_arch


def _lobby_average_rating(players: list) -> tuple[float, int]:
    ratings = []
    for p in players:
        sp = getattr(p, "sessionplayer", None)
        if not sp:
            continue
        aid = sp.get_account_id()
        if aid:
            ratings.append(tier_storage.get_rating(aid, 1000.0))
    if not ratings:
        return 1000.0, 0
    return sum(ratings) / len(ratings), len(ratings)


def rating_to_tier_label(rating: float) -> Tier:
    if rating >= 1850.0:
        return Tier.S
    if rating >= 1500.0:
        return Tier.A
    if rating >= 1200.0:
        return Tier.B
    if rating >= 900.0:
        return Tier.C
    return Tier.D


def show_lobby_tier_badge(activity) -> None:
    """shows a subtle corner indicator of the lobby's average tier."""
    if not tiers_enabled():
        return
    avg, count = _lobby_average_rating(getattr(activity, "players", []))
    if count < MIN_PLAYERS_TO_RATE:
        return
    tier = rating_to_tier_label(avg)
    color = TIER_COLORS.get(tier, (0.85, 0.88, 0.92))
    try:
        bascenev1.newnode(
            "text",
            attrs={
                "text": f"Tier {tier} Lobby",
                "h_attach": "right",
                "v_attach": "bottom",
                "h_align": "right",
                "position": (-18, 16),
                "scale": 0.55,
                "flatness": 1.0,
                "shadow": 0.5,
                "color": (*color, 0.65),
            },
        )
    except Exception:
        pass


def attach_tier_badge(spaz, player: bascenev1.Player) -> None:
    """attaches a minimal overhead [S]/[A]/[B]/[C]/[D]/[U] tag (no number rank)."""
    if not tiers_enabled():
        return
    if not player or not player.sessionplayer or not spaz.node:
        return
    account_id = player.sessionplayer.get_account_id()
    if not account_id:
        return
    p = tier_storage.get_player(account_id)
    tier = p.tier if p is not None else Tier.U
    color = TIER_COLORS.get(tier, (0.6, 0.6, 0.6))

    math = bascenev1.newnode(
        "math",
        owner=spaz.node,
        attrs={"input1": (0, 1.34, 0), "operation": "add"},
    )
    spaz.node.connectattr("torso_position", math, "input2")
    text = bascenev1.newnode(
        "text",
        owner=spaz.node,
        attrs={
            "text": f"[{tier}]",
            "in_world": True,
            "shadow": 0.5,
            "flatness": 1.0,
            "color": color,
            "scale": 0.0075,
            "h_align": "center",
        },
    )
    math.connectattr("output", text, "position")


def _announce_on_game_thread(
    messages: list[tuple[str, tuple[float, float, float]]],
    personal: list[tuple[int, str, tuple[float, float, float]]],
) -> None:
    for msg, color in messages:
        bascenev1.broadcastmessage(msg, color=color)
    for cid, msg, color in personal:
        bascenev1.broadcastmessage(msg, color=color, transient=True, clients=[cid])


def process_round(stats: bascenev1.Stats, score_activity) -> None:
    """snapshots the finished round and computes tier updates off the game thread."""
    if not tiers_enabled() or not tracker.active:
        tracker.active = False
        return

    client_ids: dict[str, int] = {}
    for entry in bascenev1.get_game_roster():
        aid = entry.get("account_id")
        cid = entry.get("client_id")
        if aid and cid is not None and int(cid) != -1:
            client_ids[str(aid)] = int(cid)

    # copy snapshot from game thread
    snapshot_events: dict[str, RoundPlayerEvents] = copy.deepcopy(tracker.events)
    winner_team_id = tracker.winner_team_id
    is_draw = tracker.is_draw
    ffa_ranks = dict(tracker.ffa_ranks)
    team_map = dict(tracker.team_map)
    round_duration = max(1.0, time.time() - tracker.round_started_at)

    # merge any final player names/teams from stats records
    for record in stats.get_records().values():
        sp = record.player
        if not sp:
            continue
        aid = sp.get_account_id()
        if not aid:
            continue
        if aid not in snapshot_events:
            snapshot_events[aid] = RoundPlayerEvents(
                joined_at=tracker.round_started_at,
                name=sp.getname(True, True),
            )
        elif not snapshot_events[aid].name:
            snapshot_events[aid].name = sp.getname(True, True)
        if aid not in team_map and getattr(sp, "sessionteam", None) is not None:
            team_map[aid] = sp.sessionteam.id

    # fallback winner from ScoreScreenActivity settings if GameActivity.end didn't set it
    if winner_team_id is None and not is_draw:
        winner = getattr(score_activity, "settings_raw", {}).get("winner")
        if winner is not None:
            winner_team_id = winner.id

    tracker.active = False

    if len(snapshot_events) < MIN_PLAYERS_TO_RATE:
        return

    threading.Thread(
        target=_compute_and_commit,
        args=(
            snapshot_events,
            winner_team_id,
            is_draw,
            ffa_ranks,
            team_map,
            round_duration,
            client_ids,
        ),
        daemon=True,
    ).start()


def _compute_and_commit(
    events: dict[str, RoundPlayerEvents],
    winner_team_id: int | None,
    is_draw: bool,
    ffa_ranks: dict[str, int],
    team_map: dict[str, int],
    round_duration: float,
    client_ids: dict[str, int],
) -> None:
    tier_storage.check_rollover()
    season = copy.deepcopy(tier_storage.get_season_snapshot())
    now = time.time()

    # ensure all participants exist in season
    for aid, ev in events.items():
        if aid not in season.players:
            season.players[aid] = PlayerTierSchema(
                account_id=aid,
                name=ev.name or "Player",
                tag=ev.tag or "",
                last_played_at=now,
            )
        else:
            if ev.name:
                season.players[aid].name = ev.name
            if ev.tag:
                season.players[aid].tag = ev.tag

    all_ratings = {aid: season.players[aid].rating for aid in events}
    all_tiers = {aid: season.players[aid].tier for aid in events}
    player_count = len(events)
    s_cutoff = _s_tier_cutoff(season.players)

    announcements: list[tuple[str, tuple[float, float, float]]] = []
    personal: list[tuple[int, str, tuple[float, float, float]]] = []

    for aid, ev in events.items():
        # skip late-joiners who barely participated (unless they abandoned)
        played_secs = now - ev.joined_at
        if not ev.abandoned and played_secs < min(15.0, round_duration * 0.4) and (ev.kills + ev.deaths + ev.objectives) == 0:
            continue

        p = season.players[aid]
        old_tier = p.tier

        # opponent average rating
        my_team = team_map.get(aid)
        if winner_team_id is None and ffa_ranks:
            opp_ratings = [r for o_aid, r in all_ratings.items() if o_aid != aid]
            opp_tiers = [t for o_aid, t in all_tiers.items() if o_aid != aid]
        else:
            opp_ratings = [
                r for o_aid, r in all_ratings.items()
                if o_aid != aid and team_map.get(o_aid) != my_team
            ]
            opp_tiers = [
                t for o_aid, t in all_tiers.items()
                if o_aid != aid and team_map.get(o_aid) != my_team
            ]
            if not opp_ratings:
                opp_ratings = [r for o_aid, r in all_ratings.items() if o_aid != aid]
                opp_tiers = [t for o_aid, t in all_tiers.items() if o_aid != aid]

        opp_avg = sum(opp_ratings) / max(1, len(opp_ratings))
        expected = 1.0 / (1.0 + 10.0 ** ((opp_avg - p.rating) / 400.0))

        # actual outcome score (0.0 .. 1.0)
        if ev.abandoned:
            actual = 0.0
            p.losses += 1
        elif is_draw:
            actual = 0.5
            p.draws += 1
        elif winner_team_id is not None and my_team is not None:
            if my_team == winner_team_id:
                actual = 1.0
                p.wins += 1
            else:
                actual = 0.0
                p.losses += 1
        elif aid in ffa_ranks and len(ffa_ranks) > 1:
            max_rank = max(ffa_ranks.values())
            actual = 1.0 - (ffa_ranks[aid] / max(1, max_rank))
            if actual >= 0.6:
                p.wins += 1
            else:
                p.losses += 1
        else:
            actual = 0.5
            p.draws += 1

        # base Elo-style delta (higher K during placement)
        k_factor = 42.0 if p.games_played < PLACEMENT_GAMES else 28.0
        outcome_delta = k_factor * (actual - expected)

        # skill pillars bonus/penalty (bounded, NO suicide penalty)
        skill_pts = (
            min(10.0, ev.kills * 1.5 - ev.deaths * 0.6)
            + min(6.0, ev.punch_kos * 2.0 + ev.throw_kos * 2.5)
            + min(6.0, ev.multi_kills * 2.0 + (2.0 if ev.first_blood else 0.0))
            + min(7.0, ev.objectives * 2.5 + ev.assists * 1.5)
            + min(8.0, ev.clutches * 4.0)
            - min(12.0, ev.betrayals * 4.0)
            - (10.0 if ev.abandoned else 0.0)
        )
        skill_pts = max(-14.0, min(16.0, skill_pts))

        delta = outcome_delta + skill_pts

        # tier-aware anti-farm: in a 3-player lobby, A/S vs only D/C gets reduced positive gain
        if delta > 0 and player_count == 3 and p.tier in (Tier.A, Tier.S):
            has_strong_opp = any(t in (Tier.B, Tier.A, Tier.S) for t in opp_tiers)
            if not has_strong_opp:
                delta *= 0.25

        if ev.abandoned:
            delta = max(-16.0, min(-9.0, delta))

        # hot streak momentum
        if delta > 2.0 and not ev.abandoned:
            p.streak += 1
            if p.streak >= STREAK_THRESHOLD:
                delta *= 1.15
                if p.streak == STREAK_THRESHOLD:
                    announcements.append(
                        (f"{p.name} is on a {p.streak}-game hot streak!", (1.0, 0.7, 0.2))
                    )
        else:
            p.streak = 0

        prev_rating = p.rating
        p.rating = round(max(500.0, p.rating + delta), 1)
        p.games_played += 1
        p.last_played_at = now
        p.last_decay_at = 0.0

        p.kills += ev.kills
        p.deaths += ev.deaths
        p.punch_kos += ev.punch_kos
        p.throw_kos += ev.throw_kos
        p.multi_kills += ev.multi_kills
        p.objectives += ev.objectives
        p.assists += ev.assists
        p.clutches += ev.clutches
        p.betrayals += ev.betrayals

        p.tier = _compute_tier(p.rating, old_tier, p.games_played, s_cutoff)
        if TIER_ORDER[p.tier] > TIER_ORDER[p.best_tier]:
            p.best_tier = p.tier
        p.archetype = _compute_archetype(p)

        if p.tier != old_tier:
            from server.notify import send_event

            if TIER_ORDER[p.tier] > TIER_ORDER[old_tier]:
                kind = "calibrated" if old_tier == Tier.U else "promoted"
                if old_tier == Tier.U:
                    announcements.append(
                        (f"{p.name} calibrated into Tier {p.tier}!", TIER_COLORS[p.tier])
                    )
                else:
                    announcements.append(
                        (f"{p.name} promoted to Tier {p.tier}!", TIER_COLORS[p.tier])
                    )
            else:
                kind = "demoted"
                announcements.append(
                    (f"{p.name} demoted to Tier {p.tier}.", (0.85, 0.45, 0.45))
                )
            try:
                send_event(
                    "tier_update",
                    account_id=aid,
                    name=p.name,
                    old_tier=str(old_tier),
                    new_tier=str(p.tier),
                    rating=round(p.rating, 1),
                    archetype=str(p.archetype),
                    kind=kind,
                    streak=int(p.streak),
                    season_id=str(season.season_id),
                )
            except Exception:
                pass

        if aid in client_ids:
            diff = round(p.rating - prev_rating)
            sign = "+" if diff >= 0 else ""
            p_color = (0.4, 0.9, 0.55) if diff >= 0 else (0.9, 0.45, 0.45)
            if p.tier == Tier.U:
                p_msg = f"Calibration {p.games_played}/{PLACEMENT_GAMES} · Tier [U]"
            else:
                p_msg = f"{sign}{diff} ({int(p.rating)}) · Tier [{p.tier}]"
            personal.append((client_ids[aid], p_msg, p_color))

    tier_storage.save_season(season)

    if announcements or personal:
        with babase.ContextRef.empty():
            babase.pushcall(
                babase.CallStrict(_announce_on_game_thread, announcements, personal),
                from_other_thread=True,
            )
