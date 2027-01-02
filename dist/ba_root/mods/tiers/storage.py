"""storage for tier seasons backed by SQLite WAL `tier_seasons` table."""

from __future__ import annotations

import json
import threading
import time

from server import config
from server.db import db
from server.storage import DATA_DIR
from tiers.schema import PlayerTierSchema, Tier, TierSeasonSchema

SEASON_DURATION_SECONDS = 60 * 24 * 3600  # 2 months (~60 days)
DECAY_GRACE_SECONDS = 14 * 24 * 3600
DECAY_PER_DAY = 10.0
DECAY_FLOOR = 1450.0

TIERS_DIR = DATA_DIR / "tiers"
SEASONS_ARCHIVE_DIR = TIERS_DIR / "seasons"

_SOFT_RESET_BASE = {
    Tier.S: 1580.0,
    Tier.A: 1280.0,
    Tier.B: 1020.0,
    Tier.C: 830.0,
    Tier.D: 750.0,
    Tier.U: 1000.0,
}


def tiers_enabled() -> bool:
    try:
        return bool(config.read().get("tiers", {}).get("enable", True))
    except Exception:
        return True


def _soft_reset_player(player: PlayerTierSchema) -> PlayerTierSchema:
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
    new_rating = round(max(750.0, base + (player.rating - 1000.0) * 0.12), 1)
    return PlayerTierSchema(
        account_id=player.account_id,
        name=player.name,
        rating=new_rating,
        tier=_tier_from_rating(new_rating),
        best_tier=player.best_tier,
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


class TierStorage:
    """reads/writes the active tier season and archives past seasons in SQLite WAL."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._mem_season: TierSeasonSchema | None = None

    def bootstrap(self) -> None:
        db.init()
        with self._lock:
            row = db.query_one(
                "SELECT season_id, data_json FROM tier_seasons WHERE is_current = 1 LIMIT 1"
            )
            if not row:
                now = time.time()
                season = TierSeasonSchema(
                    season_id="1",
                    started_at=now,
                    ends_at=now + SEASON_DURATION_SECONDS,
                )
                db.execute(
                    "INSERT OR REPLACE INTO tier_seasons (season_id, is_current, data_json) VALUES (?, 1, ?)",
                    (season.season_id, json.dumps(season.to_dict())),
                )
                self._mem_season = season
                return
            self._load_unlocked()
            if not self._rollover_if_expired_unlocked():
                self.apply_decay_unlocked()

    def _load_unlocked(self) -> TierSeasonSchema:
        row = db.query_one(
            "SELECT data_json FROM tier_seasons WHERE is_current = 1 LIMIT 1"
        )
        raw = json.loads(row["data_json"]) if row else {}
        season = TierSeasonSchema.from_dict(raw)
        if not season.started_at:
            now = time.time()
            season.started_at = now
            season.ends_at = now + SEASON_DURATION_SECONDS
        self._mem_season = season
        return season

    def apply_decay_unlocked(self) -> bool:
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
            self._persist_unlocked(season)
        return changed

    def _persist_unlocked(self, season: TierSeasonSchema) -> None:
        db.execute(
            "INSERT OR REPLACE INTO tier_seasons (season_id, is_current, data_json) VALUES (?, 1, ?)",
            (str(season.season_id), json.dumps(season.to_dict())),
        )
        self._mem_season = season

    def _rollover_if_expired_unlocked(self) -> bool:
        season = self._load_unlocked()
        now = time.time()
        if not season.ends_at or now < season.ends_at:
            return False

        next_id = str(int(season.season_id) + 1)
        new_players = {aid: _soft_reset_player(p) for aid, p in season.players.items()}
        new_season = TierSeasonSchema(
            season_id=next_id,
            started_at=now,
            ends_at=now + SEASON_DURATION_SECONDS,
            players=new_players,
        )
        with db.transaction() as c:
            c.execute(
                "INSERT OR REPLACE INTO tier_seasons (season_id, is_current, data_json) VALUES (?, 0, ?)",
                (str(season.season_id), json.dumps(season.to_dict())),
            )
            c.execute(
                "INSERT OR REPLACE INTO tier_seasons (season_id, is_current, data_json) VALUES (?, 1, ?)",
                (next_id, json.dumps(new_season.to_dict())),
            )
        self._mem_season = new_season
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
            self._persist_unlocked(season)


tier_storage = TierStorage()
