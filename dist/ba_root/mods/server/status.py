"""lightweight live game-server status snapshot shared with the API via SQLite WAL."""

from __future__ import annotations

import json
import time

from server.db import db
from server.storage import MODS_DIR

ONLINE_TTL_SECONDS = 120.0
HEARTBEAT_SECONDS = 30.0


def _clean_name(name: str) -> str:
    cleaned = "".join(ch for ch in str(name) if not ("\ue000" <= ch <= "\uf8ff")).strip()
    return cleaned or str(name)


class ServerStatusStore:
    def __init__(self) -> None:
        self._heartbeat_started = False
        self._timer = None

    def _collect_players(self) -> list[dict]:
        """collects connected clients (must run on the game logic thread)."""
        players: list[dict] = []
        try:
            import bascenev1

            from server.clients import all_clients
            from tiers.storage import tier_storage

            tier_players = tier_storage.get_season_snapshot().players
            for client in all_clients():
                aid = str(client.account_id or "")
                tp = tier_players.get(aid) if aid else None
                try:
                    ping = int(bascenev1.get_client_ping(client.client_id))
                except Exception:
                    ping = 0
                players.append({
                    "name": _clean_name(client.name or client.display_string or "Player"),
                    "account_id": aid,
                    "tag": str(client.display_string or ""),
                    "in_lobby": bool(client.in_lobby),
                    "ping": max(0, ping),
                    "tier": str(tp.tier) if tp is not None else "U",
                })
        except Exception:
            pass
        return players

    def _server_meta(self) -> tuple[str, int]:
        party_name = ""
        max_players = 0
        try:
            import tomllib

            toml_path = MODS_DIR.parents[2] / "config.toml"
            if toml_path.exists():
                cfg = tomllib.loads(toml_path.read_text(encoding="utf-8"))
                party_name = str(cfg.get("party_name") or "")
                max_players = int(cfg.get("max_party_size") or 0)
        except Exception:
            pass
        return party_name, max_players

    def update(self, activity=None, active_match: str = "") -> None:
        map_name = ""
        mode_name = ""
        try:
            import bascenev1

            if activity is None:
                activity = bascenev1.get_foreground_host_activity()
        except Exception:
            pass

        if activity is not None:
            try:
                map_obj = getattr(activity, "map", None)
                map_name = str(getattr(map_obj, "name", "") or "")
            except Exception:
                pass
            try:
                mode_name = str(getattr(activity, "name", "") or "")
            except Exception:
                pass

        if not active_match:
            try:
                from tournament.manager import manager

                if manager.active_match:
                    teams = manager.active_match.match.teams
                    active_match = f"{teams[0].name} vs {teams[1].name}"
            except Exception:
                pass

        players = self._collect_players()
        party_name, max_players = self._server_meta()
        now = time.time()
        payload = {
            "updated_at": now,
            "party_name": party_name,
            "max_players": max_players,
            "map": map_name,
            "mode": mode_name,
            "player_count": len(players),
            "players": players,
            "active_match": active_match,
        }
        # Persist off the game logic thread so heartbeats never hitch gameplay.
        db.enqueue_write(
            lambda: db.execute(
                "INSERT OR REPLACE INTO server_status (id, updated_at, data_json) "
                "VALUES (1, ?, ?)",
                (now, json.dumps(payload)),
            )
        )

    def read(self) -> dict:
        row = db.query_one("SELECT data_json FROM server_status WHERE id = 1")
        if not row:
            return {}
        try:
            return json.loads(row["data_json"])
        except json.JSONDecodeError:
            return {}

    def snapshot(self) -> dict:
        data = self.read()
        updated_at = float(data.get("updated_at") or 0.0)
        online = updated_at > 0 and (time.time() - updated_at) < ONLINE_TTL_SECONDS
        players = data.get("players") if isinstance(data.get("players"), list) else []
        return {
            "online": online,
            "updated_at": updated_at,
            "party_name": str(data.get("party_name") or ""),
            "max_players": int(data.get("max_players") or 0),
            "map": str(data.get("map") or ""),
            "mode": str(data.get("mode") or ""),
            "player_count": len(players) if online else 0,
            "players": players if online else [],
            "active_match": str(data.get("active_match") or "") if online else "",
        }

    def start_heartbeat(self, interval: float = HEARTBEAT_SECONDS) -> None:
        if self._heartbeat_started:
            return
        self._heartbeat_started = True
        self.update()
        try:
            import babase
            import bascenev1

            def _tick() -> None:
                try:
                    self.update()
                except Exception as e:
                    print(f"[status] update failed: {e}")

            with babase.ContextRef.empty():
                self._timer = bascenev1.AppTimer(interval, _tick, repeat=True)
        except Exception as e:
            print(f"[status] heartbeat failed to start: {e}")


server_status_store = ServerStatusStore()
