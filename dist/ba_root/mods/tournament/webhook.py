"""Bot-native message publisher shim (keeps the Webhook API for generator/posts).

When a topic's `*_channel_id` is configured in `mods_config.json`, messages and
images are queued durably via `event_outbox` and published/edited/deleted by the
Discord bot directly (tracked in SQLite `discord_messages`).
Falls back to legacy webhook URLs only when the corresponding channel ID is 0.
"""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import BinaryIO

import requests

from server import config
from server.db import db as cardinal_db
from server.notify import send_event
from server.storage import DATA_DIR, Storage, _file_lock
from tournament.storage import SEASONS_DIR

RENDER_OUT_DIR: Path = DATA_DIR / "render_out"

_CHANNEL_KEY_MAP = {
    "brackets": "brackets_channel_id",
    "dashboard": "dashboard_channel_id",
    "results": "results_channel_id",
    "registrations": "registrations_channel_id",
    "announcements": "announcements_channel_id",
}


def _channel_id_for(kind: str) -> int:
    cfg_key = _CHANNEL_KEY_MAP.get(kind, "dashboard_channel_id")
    try:
        return int(config.discord.get(cfg_key, 0))
    except (TypeError, ValueError):
        return 0


def _stage_file(files: dict | None) -> tuple[str | None, str | None]:
    """Saves an in-memory upload file to database/render_out/ for the bot to post."""
    if not files:
        return None, None
    item = files.get("file")
    if not item or len(item) < 2:
        return None, None
    filename, stream = item[0], item[1]
    RENDER_OUT_DIR.mkdir(parents=True, exist_ok=True)
    if hasattr(stream, "seek"):
        stream.seek(0)
    data = stream.read()
    if not data:
        return None, None
    dest = RENDER_OUT_DIR / f"{secrets.token_hex(8)}_{Path(str(filename)).name}"
    dest.write_bytes(data)
    return str(filename), str(dest)


class Webhook(Storage):
    """Publishes/edits/deletes tournament messages via the bot (or legacy webhook fallback)."""

    def __init__(self, season_id: str) -> None:
        super().__init__("webhooks.json", SEASONS_DIR / season_id)
        self.season_id = str(season_id)
        self.dashboard_url = config.discord.webhooks.dashboard
        self.results_url = config.discord.webhooks.results
        self.brackets_url = config.discord.webhooks.brackets
        self.announcements_url = config.discord.webhooks.announcements
        self.registrations_url = config.discord.webhooks.registrations
        self.session = requests.Session()

    def _legacy_url(self, kind: str) -> str:
        if kind == "results":
            return self.results_url
        if kind == "brackets":
            return self.brackets_url
        if kind == "registrations":
            return self.registrations_url
        if kind == "announcements":
            return self.announcements_url
        return self.dashboard_url

    def send(
        self,
        type: str,
        key: str,
        files: dict | None = None,
        content: str | None = None,
    ) -> None:
        channel_id = _channel_id_for(type)
        if channel_id:
            filename, image_path = _stage_file(files)
            send_event(
                "publish_post",
                season_id=self.season_id,
                kind=type,
                key=str(key),
                channel_id=channel_id,
                content=content,
                filename=filename,
                image_path=image_path,
            )
            return

        # Legacy webhook fallback while channel IDs are still 0.
        url = self._legacy_url(type)
        payload = {"content": content} if content else {}
        if files and content:
            data = {"payload_json": json.dumps(payload)}
        elif content:
            data = payload
        else:
            data = None

        response = self.session.post(url=f"{url}?wait=true", data=data, files=files)
        response.raise_for_status()
        msg_id = response.json()["id"]
        with _file_lock(self.path):
            db = self.read()
            db[key] = {"message_id": msg_id, "url": url}
            self.commit(db)
        try:
            cardinal_db.set_discord_message(
                self.season_id, "webhook", key, 0, int(msg_id), extra={"url": url}
            )
        except Exception:
            pass

    def edit(
        self,
        key: str,
        files: dict | None = None,
        content: str | None = None,
    ) -> None:
        rec = self.get(key)
        if not rec:
            return
        if rec.get("native"):
            filename, image_path = _stage_file(files)
            send_event(
                "publish_post",
                season_id=self.season_id,
                kind=rec["kind"],
                key=str(key),
                channel_id=int(rec["channel_id"]),
                content=content,
                filename=filename,
                image_path=image_path,
            )
            return

        payload: dict = {}
        if content:
            payload["content"] = content
        if files:
            payload["attachments"] = []
        url = self.message_url(rec["url"], rec["message_id"])
        self.session.patch(url=url, data={"payload_json": json.dumps(payload)}, files=files)

    def delete(self, key: str) -> None:
        rec = self.get(key)
        if not rec:
            return
        if rec.get("native"):
            send_event(
                "delete_post",
                season_id=self.season_id,
                kind=rec["kind"],
                key=str(key),
            )
            return

        with _file_lock(self.path):
            db = self.read()
            data = db.get(key)
            if not data:
                return
            url = self.message_url(data["url"], data["message_id"])
            self.session.delete(url=url)
            del db[key]
            self.commit(db)
        try:
            cardinal_db.delete_discord_message(self.season_id, "webhook", key)
        except Exception:
            pass

    def message_url(self, url: str, message_id: str) -> str:
        return f"{url}/messages/{message_id}"

    def create(self, name: str, image: BinaryIO) -> dict:
        return {"file": (name, image, f"image/{name.split('.')[-1]}")}

    def get(self, key: str) -> dict | None:
        for kind in _CHANNEL_KEY_MAP:
            rec = cardinal_db.get_discord_message(self.season_id, kind, str(key))
            if rec and rec.get("channel_id"):
                return {
                    "native": True,
                    "kind": kind,
                    "channel_id": int(rec["channel_id"]),
                    "message_id": int(rec["message_id"]),
                }
        db = self.read()
        return db.get(key)
