"""Bot-native message publisher backed by SQLite `event_outbox` and `discord_messages`.

All tournament posts (brackets, standings, match results, registrations,
announcements) are queued via `event_outbox` and published, edited, or deleted
directly by the Discord bot using each topic's `*_channel_id`.
"""

from __future__ import annotations

import secrets
from pathlib import Path
from typing import BinaryIO

from server import config
from server.db import db as cardinal_db
from server.notify import send_event
from server.storage import DATA_DIR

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
    """Saves an upload stream to database/render_out/ so the bot process can post it."""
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


class Publisher:
    """Queues tournament posts/edits/deletes for the Discord bot."""

    def __init__(self, season_id: str) -> None:
        self.season_id = str(season_id)

    def send(
        self,
        type: str,
        key: str,
        files: dict | None = None,
        content: str | None = None,
    ) -> None:
        channel_id = _channel_id_for(type)
        if not channel_id:
            print(f"[publisher] skipped '{type}/{key}': {_CHANNEL_KEY_MAP.get(type)} is not set")
            return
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

    def edit(
        self,
        key: str,
        files: dict | None = None,
        content: str | None = None,
    ) -> None:
        rec = self.get(key)
        if not rec:
            return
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

    def delete(self, key: str) -> None:
        rec = self.get(key)
        if not rec:
            return
        send_event(
            "delete_post",
            season_id=self.season_id,
            kind=rec["kind"],
            key=str(key),
        )

    def create(self, name: str, image: BinaryIO) -> dict:
        return {"file": (name, image, f"image/{name.split('.')[-1]}")}

    def get(self, key: str) -> dict | None:
        for kind in _CHANNEL_KEY_MAP:
            rec = cardinal_db.get_discord_message(self.season_id, kind, str(key))
            if rec and rec.get("channel_id"):
                return {
                    "kind": kind,
                    "channel_id": int(rec["channel_id"]),
                    "message_id": int(rec["message_id"]),
                }
        return None
