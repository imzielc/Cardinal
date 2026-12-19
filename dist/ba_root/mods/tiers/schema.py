"""schemas for the tier ranking system."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum


class Tier(StrEnum):
    U = "U"
    D = "D"
    C = "C"
    B = "B"
    A = "A"
    S = "S"


class Archetype(StrEnum):
    ALL_ROUNDER = "All-Rounder"
    BRAWLER = "Brawler"
    DEMOLITIONIST = "Demolitionist"
    CLUTCH = "Clutch"
    PLAYMAKER = "Playmaker"


TIER_ORDER = {
    Tier.U: 0,
    Tier.D: 1,
    Tier.C: 2,
    Tier.B: 3,
    Tier.A: 4,
    Tier.S: 5,
}

TIER_COLORS: dict[Tier, tuple[float, float, float]] = {
    Tier.S: (1.0, 0.85, 0.30),
    Tier.A: (0.40, 0.90, 1.00),
    Tier.B: (0.45, 0.95, 0.55),
    Tier.C: (0.85, 0.88, 0.92),
    Tier.D: (0.65, 0.65, 0.70),
    Tier.U: (0.55, 0.55, 0.60),
}

S_TIER_MIN_RATING = 1850.0
S_TIER_TOP_PERCENT = 0.10


def s_tier_cutoff(players: dict[str, PlayerTierSchema]) -> float:
    """minimum rating required for S tier based on top-percent cap."""
    ranked = sorted(
        (p.rating for p in players.values() if p.games_played >= 5),
        reverse=True,
    )
    if len(ranked) < 10:
        return S_TIER_MIN_RATING
    idx = max(0, int(len(ranked) * S_TIER_TOP_PERCENT) - 1)
    return max(S_TIER_MIN_RATING, ranked[idx])


NEXT_TIER_TARGETS = {
    Tier.D: (Tier.C, 900.0),
    Tier.C: (Tier.B, 1200.0),
    Tier.B: (Tier.A, 1500.0),
}


def next_tier_fields(p: PlayerTierSchema, s_cutoff: float) -> dict:
    """returns next tier target and remaining points, or nulls for U and S."""
    if p.tier in (Tier.U, Tier.S):
        return {"next_tier": None, "next_tier_threshold": None, "next_tier_points": None}
    if p.tier == Tier.A:
        nxt, thresh = Tier.S, s_cutoff
    else:
        nxt, thresh = NEXT_TIER_TARGETS[p.tier]
    return {
        "next_tier": str(nxt),
        "next_tier_threshold": round(thresh, 1),
        "next_tier_points": max(0, round(thresh - p.rating)),
    }


@dataclass
class PlayerTierSchema:
    account_id: str = ""
    name: str = ""
    tag: str = ""
    rating: float = 1000.0
    tier: Tier = Tier.U
    best_tier: Tier = Tier.U
    games_played: int = 0
    wins: int = 0
    losses: int = 0
    draws: int = 0
    streak: int = 0
    archetype: str = Archetype.ALL_ROUNDER
    last_played_at: float = 0.0
    last_decay_at: float = 0.0
    # rolling skill counters for archetype & stats display
    kills: int = 0
    deaths: int = 0
    punch_kos: int = 0
    throw_kos: int = 0
    multi_kills: int = 0
    objectives: int = 0
    assists: int = 0
    clutches: int = 0
    betrayals: int = 0

    @classmethod
    def from_dict(cls, data: dict) -> PlayerTierSchema:
        if not data:
            return cls()
        from pydantic import TypeAdapter

        return TypeAdapter(cls).validate_python(data)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class TierSeasonSchema:
    season_id: str = "1"
    started_at: float = 0.0
    ends_at: float = 0.0
    players: dict[str, PlayerTierSchema] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict) -> TierSeasonSchema:
        if not data:
            return cls()
        from pydantic import TypeAdapter

        return TypeAdapter(cls).validate_python(data)

    def to_dict(self) -> dict:
        return asdict(self)
