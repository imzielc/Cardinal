"""notify.py — durable state-change event emitter to the discord bot.

Persists every event into SQLite `event_outbox` (no 8 KB cap, survives bot
restarts) and rings the localhost UDP port as a low-latency wake-up doorbell.
"""

from __future__ import annotations

import json
import socket

from server import config
from server.db import db

_UDP_SOFT_LIMIT = 7500


def _port() -> int:
    try:
        return int(config.discord.get("bot_port", 9002))
    except (TypeError, ValueError):
        return 0


def _ring_doorbell(payload_bytes: bytes) -> bool:
    port = _port()
    if not port:
        return False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(payload_bytes, ("127.0.0.1", port))
        return True
    except OSError:
        return False


def send_event(event: str, **kwargs) -> bool:
    """Persists an event into event_outbox and rings the bot's UDP doorbell.

    Returns True when the event was durably queued (or sent via UDP fallback).
    """
    persisted = False
    try:
        db.enqueue_event(event, kwargs)
        persisted = True
    except Exception as exc:
        print(f"[notify] outbox enqueue failed for '{event}': {exc}")

    if persisted:
        doorbell = json.dumps({"event": "__doorbell__"}).encode("utf-8")
        _ring_doorbell(doorbell)
        return True

    # Fallback: direct UDP send if SQLite is unexpectedly unavailable.
    raw = json.dumps({"event": event, **kwargs}).encode("utf-8")
    if len(raw) > _UDP_SOFT_LIMIT:
        return False
    return _ring_doorbell(raw)
