"""internal bracket seeding from active tiers and past season placements."""

from __future__ import annotations

import random

from tournament import seasons
from tournament.registration import Registration

_NEUTRAL_TIER_RATING = 1150.0
_PLACEMENT_BONUS = {1: 350.0, 2: 240.0, 3: 160.0, 4: 90.0}
_MAX_PLAYER_PEDIGREE = 500.0


def _tier_rating(account_id: str) -> float:
    try:
        from tiers.schema import Tier
        from tiers.storage import tier_storage

        player = tier_storage.get_player(account_id)
        if player is not None and player.tier != Tier.U:
            return float(player.rating)
    except Exception:
        pass
    return _NEUTRAL_TIER_RATING


def _pedigree_map(current_season_id: str) -> dict[str, float]:
    """builds account_id -> tournament placement bonus from completed seasons."""
    from server.enums import TournamentStage
    from tournament.brackets import Brackets

    scores: dict[str, float] = {}
    try:
        all_seasons = seasons.read().seasons
    except Exception:
        return scores

    for sid, season in sorted(
        all_seasons.items(), key=lambda item: int(item[0]) if item[0].isdigit() else 0, reverse=True
    ):
        if sid == current_season_id or season.stage != TournamentStage.COMPLETED:
            continue
        try:
            placements = Brackets(sid).read_meta().placements
            reg_teams = Registration(sid).read().teams
        except Exception:
            continue

        for p in placements:
            bonus = _PLACEMENT_BONUS.get(p.rank, 0.0)
            if bonus <= 0:
                continue
            team = reg_teams.get(p.team)
            if team is None:
                continue
            for member in team.mains:
                aid = member.account_id
                if not aid:
                    continue
                prev = scores.get(aid, 0.0)
                # first recorded placement counts full, older/extra ones count half
                add = bonus if prev == 0.0 else bonus * 0.5
                scores[aid] = min(_MAX_PLAYER_PEDIGREE, prev + add)
    return scores


def seed_teams(season_id: str, teams: list[str], rng: random.Random | None = None) -> list[str]:
    """orders teams strongest-first for bracket placement. falls back to random on error."""
    if len(teams) <= 1:
        return list(teams)
    rng = rng or random.Random()
    try:
        reg_teams = Registration(season_id).read().teams
    except Exception:
        shuffled = list(teams)
        rng.shuffle(shuffled)
        return shuffled

    pedigree = _pedigree_map(season_id)
    scored: list[tuple[float, float, str]] = []
    for name in teams:
        team = reg_teams.get(name)
        mains = team.mains if team else []
        if mains:
            tier_avg = sum(_tier_rating(m.account_id) for m in mains) / len(mains)
            ped_avg = sum(pedigree.get(m.account_id, 0.0) for m in mains) / len(mains)
            score = tier_avg + ped_avg
        else:
            score = _NEUTRAL_TIER_RATING
        scored.append((score, rng.random(), name))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [name for _, _, name in scored]
