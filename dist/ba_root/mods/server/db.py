"""SQLite WAL storage core for Cardinal v2.

Stdlib sqlite3 only — zero extra dependencies, safe across game/bot/api processes.
Game-thread callers should use `enqueue_write()` for non-critical writes so the
logic thread never blocks on disk I/O.
"""

from __future__ import annotations

import contextlib
import json
import queue
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

from server.storage import DATA_DIR

DB_PATH: Path = DATA_DIR / "cardinal.db"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS seasons (
    id TEXT PRIMARY KEY,
    series TEXT NOT NULL,
    type TEXT NOT NULL,
    mode TEXT NOT NULL,
    stage TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT '',
    completed_at TEXT NOT NULL DEFAULT '',
    participant_role_id INTEGER NOT NULL DEFAULT 0,
    champion TEXT NOT NULL DEFAULT '',
    team_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS teams (
    season_id TEXT NOT NULL,
    id TEXT NOT NULL,
    captain TEXT NOT NULL,
    status TEXT NOT NULL,
    thread_id INTEGER NOT NULL DEFAULT 0,
    invitation_message_id INTEGER NOT NULL DEFAULT 0,
    expires_at REAL NOT NULL DEFAULT 0,
    declined_json TEXT NOT NULL DEFAULT '{}',
    role_id INTEGER NOT NULL DEFAULT 0,
    reminders_sent INTEGER NOT NULL DEFAULT 0,
    last_reminded_at REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (season_id, id),
    FOREIGN KEY (season_id) REFERENCES seasons(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS team_members (
    season_id TEXT NOT NULL,
    team_id TEXT NOT NULL,
    discord_id TEXT NOT NULL,
    account_id TEXT NOT NULL DEFAULT '',
    device_uuid TEXT NOT NULL DEFAULT '',
    accepted INTEGER NOT NULL DEFAULT 0,
    invited_at REAL NOT NULL DEFAULT 0,
    role TEXT NOT NULL DEFAULT 'main',
    uuid_history_json TEXT NOT NULL DEFAULT '[]',
    pending_uuid TEXT NOT NULL DEFAULT '',
    pending_at REAL NOT NULL DEFAULT 0,
    last_rejected_uuid TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (season_id, team_id, discord_id),
    FOREIGN KEY (season_id, team_id) REFERENCES teams(season_id, id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS waitlist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    season_id TEXT NOT NULL,
    captain_discord_id TEXT NOT NULL,
    team_name TEXT NOT NULL,
    invited_member_ids_json TEXT NOT NULL DEFAULT '[]',
    added_at REAL NOT NULL DEFAULT 0,
    FOREIGN KEY (season_id) REFERENCES seasons(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS link_codes (
    code TEXT PRIMARY KEY,
    discord_id TEXT NOT NULL,
    expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS account_links (
    discord_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS brackets_meta (
    season_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    started INTEGER NOT NULL DEFAULT 0,
    active_rounds_json TEXT NOT NULL DEFAULT '[]',
    total_rounds INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    placements_json TEXT NOT NULL DEFAULT '[]',
    pending_round_start_json TEXT NOT NULL DEFAULT '[]',
    FOREIGN KEY (season_id) REFERENCES seasons(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS groups (
    season_id TEXT NOT NULL,
    group_id TEXT NOT NULL,
    winning_teams_per_group INTEGER NOT NULL DEFAULT 0,
    group_stage_status TEXT NOT NULL DEFAULT 'PENDING',
    standings_json TEXT NOT NULL DEFAULT '[]',
    standings_sorted_json TEXT NOT NULL DEFAULT '[]',
    role_id INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (season_id, group_id),
    FOREIGN KEY (season_id) REFERENCES seasons(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS rounds (
    season_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    round_id TEXT NOT NULL,
    number INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    PRIMARY KEY (season_id, scope, round_id),
    FOREIGN KEY (season_id) REFERENCES seasons(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS matches (
    season_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    round_id TEXT NOT NULL,
    match_id TEXT NOT NULL,
    data_json TEXT NOT NULL,
    status TEXT NOT NULL,
    PRIMARY KEY (season_id, scope, round_id, match_id),
    FOREIGN KEY (season_id, scope, round_id) REFERENCES rounds(season_id, scope, round_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS votes (
    season_id TEXT NOT NULL,
    id TEXT NOT NULL,
    team_id TEXT NOT NULL,
    out_discord_id TEXT NOT NULL,
    in_discord_id TEXT NOT NULL,
    in_account_id TEXT NOT NULL DEFAULT '',
    requested_by TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    closes_at REAL NOT NULL DEFAULT 0,
    votes_json TEXT NOT NULL DEFAULT '{}',
    state TEXT NOT NULL DEFAULT 'OPEN',
    message_id INTEGER NOT NULL DEFAULT 0,
    channel_id INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (season_id, id),
    FOREIGN KEY (season_id) REFERENCES seasons(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS stats (
    scope TEXT NOT NULL,
    account_id TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    score INTEGER NOT NULL DEFAULT 0,
    kills INTEGER NOT NULL DEFAULT 0,
    deaths INTEGER NOT NULL DEFAULT 0,
    games INTEGER NOT NULL DEFAULT 0,
    rank INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (scope, account_id)
);

CREATE TABLE IF NOT EXISTS tier_seasons (
    season_id TEXT PRIMARY KEY,
    is_current INTEGER NOT NULL DEFAULT 0,
    data_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS roles (
    role_name TEXT PRIMARY KEY,
    members_json TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS auth_users (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS server_status (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    updated_at REAL NOT NULL DEFAULT 0,
    data_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS api_revoked (
    jti TEXT PRIMARY KEY,
    expires_at REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS api_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    entry_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS discord_messages (
    season_id TEXT NOT NULL DEFAULT '0',
    kind TEXT NOT NULL,
    msg_key TEXT NOT NULL,
    channel_id INTEGER NOT NULL DEFAULT 0,
    message_id INTEGER NOT NULL DEFAULT 0,
    extra_json TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (season_id, kind, msg_key)
);

CREATE TABLE IF NOT EXISTS event_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    processed_at REAL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_event_outbox_pending
    ON event_outbox(id) WHERE processed_at IS NULL;

CREATE TABLE IF NOT EXISTS game_commands (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    command TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    processed_at REAL
);

CREATE INDEX IF NOT EXISTS idx_game_commands_pending
    ON game_commands(id) WHERE processed_at IS NULL;
"""


class Database:
    """Thread-local SQLite WAL wrapper shared across game, bot, and API."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else DB_PATH
        self._local = threading.local()
        self._init_lock = threading.Lock()
        self._initialized = False
        self._writer_queue: queue.Queue[Callable[[], Any] | None] = queue.Queue()
        self._writer_thread: threading.Thread | None = None
        self._writer_lock = threading.Lock()

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.path),
            timeout=5.0,
            isolation_level=None,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def conn(self) -> sqlite3.Connection:
        if not self._initialized:
            self.init()
        c = getattr(self._local, "conn", None)
        if c is None or getattr(self._local, "path", None) != self.path:
            c = self._connect()
            self._local.conn = c
            self._local.path = self.path
        return c

    def init(self) -> None:
        with self._init_lock:
            if self._initialized and self.path.exists():
                return
            c = self._connect()
            self._local.conn = c
            self._local.path = self.path
            c.executescript(SCHEMA_SQL)
            self._initialized = True

    @contextlib.contextmanager
    def transaction(self):
        c = self.conn()
        c.execute("BEGIN IMMEDIATE;")
        try:
            yield c
            c.execute("COMMIT;")
        except Exception:
            c.execute("ROLLBACK;")
            raise

    def execute(self, sql: str, params: tuple | list = ()) -> sqlite3.Cursor:
        return self.conn().execute(sql, params)

    def query_one(self, sql: str, params: tuple | list = ()) -> sqlite3.Row | None:
        return self.conn().execute(sql, params).fetchone()

    def query_all(self, sql: str, params: tuple | list = ()) -> list[sqlite3.Row]:
        return self.conn().execute(sql, params).fetchall()

    def close_thread_conn(self) -> None:
        c = getattr(self._local, "conn", None)
        if c is not None:
            with contextlib.suppress(sqlite3.Error):
                c.close()
            self._local.conn = None

    def backup(self, dest_path: Path) -> Path:
        """Creates a consistent online backup safe while WAL writers are active."""
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        src = self.conn()
        with contextlib.closing(sqlite3.connect(str(dest))) as dst:
            src.backup(dst)
        return dest

    # ---- background writer (keeps the game logic thread non-blocking) ----

    def _start_writer(self) -> None:
        with self._writer_lock:
            if self._writer_thread is not None and self._writer_thread.is_alive():
                return

            def _loop() -> None:
                while True:
                    job = self._writer_queue.get()
                    if job is None:
                        break
                    try:
                        job()
                    except Exception as exc:
                        print(f"[db] background write failed: {exc}")
                    finally:
                        self._writer_queue.task_done()

            self._writer_thread = threading.Thread(
                target=_loop, daemon=True, name="cardinal-db-writer"
            )
            self._writer_thread.start()

    def enqueue_write(self, fn: Callable[[], Any]) -> None:
        """Schedules a write on the process-local background writer thread."""
        self._start_writer()
        self._writer_queue.put(fn)

    # ---- event_outbox helpers ----

    def enqueue_event(self, event: str, payload: dict[str, Any]) -> int:
        cur = self.execute(
            "INSERT INTO event_outbox (event, payload_json, created_at) VALUES (?, ?, ?)",
            (event, json.dumps(payload), time.time()),
        )
        return int(cur.lastrowid)

    def pending_events(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.query_all(
            "SELECT id, event, payload_json, created_at, attempts "
            "FROM event_outbox WHERE processed_at IS NULL ORDER BY id ASC LIMIT ?",
            (limit,),
        )
        out: list[dict[str, Any]] = []
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except json.JSONDecodeError:
                payload = {}
            out.append({
                "id": row["id"],
                "event": row["event"],
                "payload": payload,
                "created_at": row["created_at"],
                "attempts": row["attempts"],
            })
        return out

    def mark_event_processed(self, event_id: int) -> None:
        self.execute(
            "UPDATE event_outbox SET processed_at = ?, attempts = attempts + 1 WHERE id = ?",
            (time.time(), event_id),
        )

    def mark_event_failed(self, event_id: int, error: str) -> None:
        self.execute(
            "UPDATE event_outbox SET attempts = attempts + 1, last_error = ? WHERE id = ?",
            (str(error)[:500], event_id),
        )

    # ---- game_commands helpers ----

    def enqueue_game_command(self, command: str, payload: dict[str, Any] | None = None) -> int:
        cur = self.execute(
            "INSERT INTO game_commands (command, payload_json, created_at) VALUES (?, ?, ?)",
            (command, json.dumps(payload or {}), time.time()),
        )
        return int(cur.lastrowid)

    def pending_game_commands(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.query_all(
            "SELECT id, command, payload_json, created_at "
            "FROM game_commands WHERE processed_at IS NULL ORDER BY id ASC LIMIT ?",
            (limit,),
        )
        out: list[dict[str, Any]] = []
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except json.JSONDecodeError:
                payload = {}
            out.append({
                "id": row["id"],
                "command": row["command"],
                "payload": payload,
                "created_at": row["created_at"],
            })
        return out

    def mark_game_command_processed(self, cmd_id: int) -> None:
        self.execute(
            "UPDATE game_commands SET processed_at = ? WHERE id = ?",
            (time.time(), cmd_id),
        )

    # ---- discord_messages registry helpers ----

    def set_discord_message(
        self,
        season_id: str,
        kind: str,
        msg_key: str,
        channel_id: int,
        message_id: int,
        extra: dict[str, Any] | None = None,
    ) -> None:
        self.execute(
            "INSERT INTO discord_messages "
            "(season_id, kind, msg_key, channel_id, message_id, extra_json, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(season_id, kind, msg_key) DO UPDATE SET "
            "channel_id=excluded.channel_id, message_id=excluded.message_id, "
            "extra_json=excluded.extra_json, updated_at=excluded.updated_at",
            (
                str(season_id),
                kind,
                msg_key,
                int(channel_id),
                int(message_id),
                json.dumps(extra or {}),
                time.time(),
            ),
        )

    def get_discord_message(
        self, season_id: str, kind: str, msg_key: str
    ) -> dict[str, Any] | None:
        row = self.query_one(
            "SELECT season_id, kind, msg_key, channel_id, message_id, extra_json, updated_at "
            "FROM discord_messages WHERE season_id = ? AND kind = ? AND msg_key = ?",
            (str(season_id), kind, msg_key),
        )
        if row is None:
            return None
        try:
            extra = json.loads(row["extra_json"])
        except json.JSONDecodeError:
            extra = {}
        return {
            "season_id": row["season_id"],
            "kind": row["kind"],
            "key": row["msg_key"],
            "channel_id": row["channel_id"],
            "message_id": row["message_id"],
            "extra": extra,
            "updated_at": row["updated_at"],
        }

    def delete_discord_message(self, season_id: str, kind: str, msg_key: str) -> None:
        self.execute(
            "DELETE FROM discord_messages WHERE season_id = ? AND kind = ? AND msg_key = ?",
            (str(season_id), kind, msg_key),
        )

    def list_discord_messages(
        self, season_id: str | None = None, kind: str | None = None
    ) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if season_id is not None:
            clauses.append("season_id = ?")
            params.append(str(season_id))
        if kind is not None:
            clauses.append("kind = ?")
            params.append(kind)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.query_all(
            f"SELECT season_id, kind, msg_key, channel_id, message_id, extra_json, updated_at "
            f"FROM discord_messages{where} ORDER BY updated_at ASC",
            params,
        )
        out: list[dict[str, Any]] = []
        for row in rows:
            try:
                extra = json.loads(row["extra_json"])
            except json.JSONDecodeError:
                extra = {}
            out.append({
                "season_id": row["season_id"],
                "kind": row["kind"],
                "key": row["msg_key"],
                "channel_id": row["channel_id"],
                "message_id": row["message_id"],
                "extra": extra,
                "updated_at": row["updated_at"],
            })
        return out


db = Database()
