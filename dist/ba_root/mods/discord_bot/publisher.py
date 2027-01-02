"""Bot-native Discord message publisher backed by cardinal.db `discord_messages`.

Replaces the legacy 5-webhook publishing path incrementally so the bot owns
posting, editing, deleting, and attaching interactive views directly.
"""

from __future__ import annotations

import io
from typing import Any

import discord
from discord.ext import commands

from server.db import db


def _to_file(filename: str | None, image: bytes | None) -> discord.File | None:
    if not filename or not image:
        return None
    return discord.File(io.BytesIO(image), filename=filename)


async def publish_message(
    bot: commands.Bot,
    season_id: str,
    kind: str,
    key: str,
    channel_id: int,
    *,
    content: str | None = None,
    filename: str | None = None,
    image: bytes | None = None,
    view: discord.ui.View | discord.ui.LayoutView | None = None,
    allowed_mentions: discord.AllowedMentions | None = None,
    extra: dict[str, Any] | None = None,
) -> discord.Message | None:
    """Posts a message or edits the tracked message for (season_id, kind, key)."""
    if not channel_id:
        return None

    record = db.get_discord_message(season_id, kind, key)
    if record and record["channel_id"] and record["message_id"]:
        try:
            channel = bot.get_channel(record["channel_id"]) or await bot.fetch_channel(
                record["channel_id"]
            )
            msg = await channel.fetch_message(record["message_id"])
            file = _to_file(filename, image)
            edit_kwargs: dict[str, Any] = {}
            if content is not None:
                edit_kwargs["content"] = content
            if view is not None:
                edit_kwargs["view"] = view
            if file is not None:
                edit_kwargs["attachments"] = [file]
            if allowed_mentions is not None:
                edit_kwargs["allowed_mentions"] = allowed_mentions
            await msg.edit(**edit_kwargs)
            db.set_discord_message(
                season_id, kind, key, record["channel_id"], msg.id, extra=extra or record["extra"]
            )
            return msg
        except (discord.NotFound, discord.HTTPException):
            db.delete_discord_message(season_id, kind, key)

    channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
    file = _to_file(filename, image)
    send_kwargs: dict[str, Any] = {}
    if content is not None:
        send_kwargs["content"] = content
    if file is not None:
        send_kwargs["file"] = file
    if view is not None:
        send_kwargs["view"] = view
    if allowed_mentions is not None:
        send_kwargs["allowed_mentions"] = allowed_mentions
    msg = await channel.send(**send_kwargs)
    db.set_discord_message(season_id, kind, key, channel_id, msg.id, extra=extra)
    return msg


async def delete_message(
    bot: commands.Bot,
    season_id: str,
    kind: str,
    key: str,
) -> bool:
    """Deletes the tracked Discord message and removes its registry row."""
    record = db.get_discord_message(season_id, kind, key)
    if record is None:
        return False
    channel_id = int(record.get("channel_id") or 0)
    message_id = int(record.get("message_id") or 0)
    if channel_id and message_id:
        try:
            channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
            msg = await channel.fetch_message(message_id)
            await msg.delete()
        except Exception:
            pass
    db.delete_discord_message(season_id, kind, key)
    return True
