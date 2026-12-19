"""lightweight live game-server status snapshot shared with the API via disk."""

from __future__ import annotations

import time

from server.storage import DATA_DIR, Storage

ONLINE_TTL_SECONDS = 180.0


class ServerStatusStore(Storage):
    def __init__(self) -> None:
        super().__init__("server_status.json", DATA_DIR)

    def update(self, activity=None, active_match: str = "") -> None:
        map_name = ""
        mode_name = ""
        player_count = 0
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
            try:
                player_count = len(getattr(activity, "players", []) or [])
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
        try:
            self.commit({
                "updated_at": time.time(),
                "map": map_name,
                "mode": mode_name,
                "player_count": player_count,
                "active_match": active_match,
            })
        except Exception:
            pass

    def snapshot(self) -> dict:
        data = self.read()
        updated_at = float(data.get("updated_at") or 0.0)
        return {
            "online": updated_at > 0 and (time.time() - updated_at) < ONLINE_TTL_SECONDS,
            "updated_at": updated_at,
            "map": str(data.get("map") or ""),
            "mode": str(data.get("mode") or ""),
            "player_count": int(data.get("player_count") or 0),
            "active_match": str(data.get("active_match") or ""),
        }

    def start_heartbeat(self, interval: float = 60.0) -> None:
        """writes an immediate status snapshot and refreshes updated_at periodically."""
        import threading

        def _loop() -> None:
            while True:
                try:
                    data = self.read()
                    data["updated_at"] = time.time()
                    self.commit(data)
                except Exception:
                    pass
                time.sleep(interval)

        threading.Thread(target=_loop, daemon=True, name="server-status-heartbeat").start()


server_status_store = ServerStatusStore()
