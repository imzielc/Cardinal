"""storage for tier seasons with an in-memory read cache."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from server import config
from server.storage import DATA_DIR, Storage
from tiers.schema import PlayerTierSchema, Tier, TierSeasonSchema

SEASON_DURATION_SECONDS = 60 * 24 * 3600  # 2 months (~60 days)
DECAY_GRACE_SECONDS = 14 * 24 * 3600
DECAY_PER_DAY = 10.0
DECAY_FLOOR = 1450.0


def tiers_enabled() -> bool:
    try:
        return bool(config.read().get("tiers", {}).get("enable", True))
    except Exception:
        return True
TIERS_DIR = DATA_DIR / "tiers"
SEASONS_ARCHIVE_DIR = TIERS_DIR / "seasons"

# soft reset targets: everyone drops down so next season is a climb back up,
# never a full wipe to 1000.
_SOFT_RESET_BASE = {
    Tier.S: 1580.0,   # drops into A
    Tier.A: 1280.0,   # drops into B
    Tier.B: 1020.0,   # drops into C
    Tier.C: 830.0,    # drops into D
    Tier.D: 750.0,    # stays D
    Tier.U: 1000.0,
}


def _soft_reset_player(player: PlayerTierSchema) -> PlayerTierSchema:
    """compresses a player downward by ~1 tier for the new season."""
    if player.tier == Tier.U or player.games_played < 5:
        return PlayerTierSchema(
            account_id=player.account_id,
            name=player.name,
            rating=1000.0,
            tier=Tier.U,
            best_tier=player.best_tier,
            last_played_at=player.last_played_at,
        )

    base = _SOFT_RESET_BASE.get(player.tier, 900.0)
    # preserve a small fraction of their excess within the tier
    new_rating = round(max(750.0, base + (player.rating - 1000.0) * 0.12), 1)
    new_tier = _tier_from_rating(new_rating)
    return PlayerTierSchema(
        account_id=player.account_id,
        name=player.name,
        rating=new_rating,
        tier=new_tier,
        best_tier=player.best_tier,
        # start with 5 games_played so returning ranked players don't re-enter U
        games_played=5,
        last_played_at=player.last_played_at,
    )


def _tier_from_rating(rating: float) -> Tier:
    if rating >= 1850.0:
        return Tier.S
    if rating >= 1500.0:
        return Tier.A
    if rating >= 1200.0:
        return Tier.B
    if rating >= 900.0:
        return Tier.C
    return Tier.D


class TierStorage(Storage):
    """reads/writes the active tier season and archives past seasons."""

    def __init__(self) -> None:
        super().__init__("current.json", TIERS_DIR)
        SEASONS_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._mem_season: TierSeasonSchema | None = None
        self._mem_mtime: float = -1.0

    def _current_mtime(self) -> float:
        try:
            return self.path.stat().st_mtime
        except OSError:
            return -1.0

    def bootstrap(self) -> None:
        with self._lock:
            if not self.path.exists():
                now = time.time()
                season = TierSeasonSchema(
                    season_id="1",
                    started_at=now,
                    ends_at=now + SEASON_DURATION_SECONDS,
                )
                self.commit(season.to_dict())
                self._mem_season = season
                self._mem_mtime = self._current_mtime()
                return
            self._load_unlocked()
            if not self._rollover_if_expired_unlocked():
                self.apply_decay_unlocked()

    def apply_decay_unlocked(self) -> bool:
        """lazily decays A/S players inactive for 14+ days toward B floor."""
        season = self._load_unlocked()
        now = time.time()
        changed = False
        for p in season.players.values():
            if p.tier not in (Tier.A, Tier.S) or not p.last_played_at:
                continue
            grace_end = p.last_played_at + DECAY_GRACE_SECONDS
            if now < grace_end:
                continue
            ref = max(grace_end, p.last_decay_at)
            days = int((now - ref) // 86400)
            if days < 1 or p.rating <= DECAY_FLOOR:
                continue
            p.rating = round(max(DECAY_FLOOR, p.rating - days * DECAY_PER_DAY), 1)
            p.last_decay_at = now
            p.tier = _tier_from_rating(p.rating)
            changed = True
        if changed:
            self.commit(season.to_dict())
            self._mem_mtime = self._current_mtime()
        return changed

    def _load_unlocked(self) -> TierSeasonSchema:
        mtime = self._current_mtime()
        if self._mem_season is None or mtime != self._mem_mtime:
            raw = self.read()
            self._mem_season = TierSeasonSchema.from_dict(raw)
            if not self._mem_season.started_at:
                now = time.time()
                self._mem_season.started_at = now
                self._mem_season.ends_at = now + SEASON_DURATION_SECONDS
            self._mem_mtime = mtime
        return self._mem_season

    def _rollover_if_expired_unlocked(self) -> bool:
        season = self._load_unlocked()
        now = time.time()
        if not season.ends_at or now < season.ends_at:
            return False

        # archive completed season (never deleted)
        archive_path: Path = SEASONS_ARCHIVE_DIR / f"{season.season_id}.json"
        self.commit(season.to_dict(), external_path=archive_path)

        next_id = str(int(season.season_id) + 1)
        new_players = {
            aid: _soft_reset_player(p) for aid, p in season.players.items()
        }
        new_season = TierSeasonSchema(
            season_id=next_id,
            started_at=now,
            ends_at=now + SEASON_DURATION_SECONDS,
            players=new_players,
        )
        self.commit(new_season.to_dict())
        self._mem_season = new_season
        self._mem_mtime = self._current_mtime()
        print(f"[tiers] rolled over to Tier Season {next_id}")
        return True

    def check_rollover(self) -> bool:
        with self._lock:
            if self._rollover_if_expired_unlocked():
                return True
            self.apply_decay_unlocked()
            return False

    def top_players(self, limit: int = 5) -> list[PlayerTierSchema]:
        with self._lock:
            season = self._load_unlocked()
            ranked = [p for p in season.players.values() if p.tier != Tier.U]
            ranked.sort(key=lambda p: p.rating, reverse=True)
            return ranked[:limit]

    def get_season_snapshot(self) -> TierSeasonSchema:
        with self._lock:
            return self._load_unlocked()

    def get_player(self, account_id: str) -> PlayerTierSchema | None:
        if not account_id:
            return None
        with self._lock:
            season = self._load_unlocked()
            return season.players.get(account_id)

    def get_rating(self, account_id: str, default: float = 1000.0) -> float:
        p = self.get_player(account_id)
        return p.rating if p is not None else default

    def save_season(self, season: TierSeasonSchema) -> None:
        with self._lock:
            self.commit(season.to_dict())
            self._mem_season = season
            self._mem_mtime = self._current_mtime()


tier_storage = TierStorage()
