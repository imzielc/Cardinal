"""CLI helper for safely inspecting, backing up, and exporting cardinal.db.

Usage (from repo root with PYTHONPATH=dist/ba_root/mods):
    uv run python -m server.db_tool status
    uv run python -m server.db_tool backup [output.db]
    uv run python -m server.db_tool dump-json [output_dir]
    uv run python -m server.db_tool events
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from server.db import Database, db as default_db

TABLES = [
    "meta",
    "seasons",
    "teams",
    "team_members",
    "waitlist",
    "link_codes",
    "account_links",
    "brackets_meta",
    "groups",
    "rounds",
    "matches",
    "votes",
    "stats",
    "tier_seasons",
    "roles",
    "auth_users",
    "server_status",
    "api_revoked",
    "api_audit",
    "discord_messages",
    "event_outbox",
    "game_commands",
]


def cmd_status(database: Database) -> None:
    database.init()
    size = database.path.stat().st_size if database.path.exists() else 0
    mode = database.query_one("PRAGMA journal_mode;")
    print(f"DB: {database.path} ({size:,} bytes, journal_mode={mode[0] if mode else '?'})")
    for table in TABLES:
        row = database.query_one(f"SELECT COUNT(*) AS c FROM {table}")
        count = row["c"] if row else 0
        print(f"  {table:<20} {count}")


def cmd_backup(database: Database, target: str | None = None) -> None:
    if target is None:
        stamp = time.strftime("%Y%m%d_%H%M%S")
        dest = database.path.parent / f"cardinal_backup_{stamp}.db"
    else:
        dest = Path(target)
    database.backup(dest)
    print(f"Backed up to {dest} ({dest.stat().st_size:,} bytes)")


def cmd_dump_json(database: Database, target: str | None = None) -> None:
    out_dir = Path(target) if target else database.path.parent / "dump_json"
    out_dir.mkdir(parents=True, exist_ok=True)
    for table in TABLES:
        rows = [dict(r) for r in database.query_all(f"SELECT * FROM {table}")]
        out_path = out_dir / f"{table}.json"
        out_path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print(f"Exported {len(TABLES)} tables to {out_dir}")


def cmd_events(database: Database) -> None:
    rows = database.query_all(
        "SELECT id, event, created_at, processed_at, attempts, last_error "
        "FROM event_outbox ORDER BY id DESC LIMIT 25"
    )
    if not rows:
        print("No event_outbox rows.")
        return
    for r in rows:
        state = "done" if r["processed_at"] else "pending"
        err = f" err={r['last_error']}" if r["last_error"] else ""
        print(f"#{r['id']} [{state}] {r['event']} attempts={r['attempts']}{err}")


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return
    cmd = args[0]
    if cmd == "status":
        cmd_status(default_db)
    elif cmd == "backup":
        cmd_backup(default_db, args[1] if len(args) > 1 else None)
    elif cmd == "dump-json":
        cmd_dump_json(default_db, args[1] if len(args) > 1 else None)
    elif cmd == "events":
        cmd_events(default_db)
    else:
        print(f"Unknown command: {cmd}")
        sys.exit(1)


if __name__ == "__main__":
    main()
