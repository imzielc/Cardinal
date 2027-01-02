"""One-time, idempotent migration from Cardinal v1 JSON database/ to SQLite WAL.

Creates a full copy of database/ at database_v1_backup/ before writing cardinal.db.

Usage (from repo root with PYTHONPATH=dist/ba_root/mods):
    uv run python -m server.migrate_v1_to_v2 [data_dir] [db_path]
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from server.db import Database
from server.storage import DATA_DIR


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _backup_v1(data_dir: Path) -> Path | None:
    if not data_dir.exists():
        return None
    backup_dir = data_dir.parent / "database_v1_backup"
    if backup_dir.exists():
        return backup_dir
    shutil.copytree(
        data_dir,
        backup_dir,
        ignore=shutil.ignore_patterns("cardinal.db*", "*.lock", "*.tmp"),
    )
    return backup_dir


def migrate(data_dir: Path | None = None, db_path: Path | None = None) -> dict[str, int]:
    src = Path(data_dir) if data_dir is not None else DATA_DIR
    target_db = Path(db_path) if db_path is not None else src / "cardinal.db"
    database = Database(target_db)
    database.init()

    backup = _backup_v1(src)
    if backup:
        print(f"[migrate] v1 backup at {backup}")

    counts: dict[str, int] = {}
    seasons_dir = src / "tournament" / "seasons"

    with database.transaction() as c:
        # ---- seasons.json ----
        seasons_data = _read_json(seasons_dir / "seasons.json")
        if isinstance(seasons_data, dict):
            for key in ("active_season", "panel_channel_id", "panel_message_id"):
                if key in seasons_data:
                    c.execute(
                        "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                        (key, str(seasons_data[key])),
                    )
            for sid, s in (seasons_data.get("seasons") or {}).items():
                c.execute(
                    "INSERT OR REPLACE INTO seasons "
                    "(id, series, type, mode, stage, created_at, completed_at, "
                    "participant_role_id, champion, team_count) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        str(sid),
                        str(s.get("series") or "BO3"),
                        str(s.get("type") or "SOLO"),
                        str(s.get("mode") or "SINGLE_ELIMINATION"),
                        str(s.get("stage") or "NONE"),
                        str(s.get("created_at") or ""),
                        str(s.get("completed_at") or ""),
                        int(s.get("participant_role_id") or 0),
                        str(s.get("champion") or ""),
                        int(s.get("team_count") or 0),
                    ),
                )
                counts["seasons"] = counts.get("seasons", 0) + 1

        # ---- linked.json ----
        linked = _read_json(src / "tournament" / "linked.json")
        if isinstance(linked, dict):
            for code, entry in (linked.get("codes") or {}).items():
                c.execute(
                    "INSERT OR REPLACE INTO link_codes (code, discord_id, expires_at) VALUES (?, ?, ?)",
                    (str(code), str(entry.get("discord_id") or ""), float(entry.get("expires_at") or 0.0)),
                )
                counts["link_codes"] = counts.get("link_codes", 0) + 1
            for did, aid in (linked.get("links") or {}).items():
                c.execute(
                    "INSERT OR REPLACE INTO account_links (discord_id, account_id) VALUES (?, ?)",
                    (str(did), str(aid)),
                )
                counts["account_links"] = counts.get("account_links", 0) + 1

        # ---- per-season folders ----
        if seasons_dir.exists():
            for child in sorted(seasons_dir.iterdir()):
                if not child.is_dir() or not child.name.isdigit():
                    continue
                sid = child.name
                c.execute(
                    "INSERT OR IGNORE INTO seasons (id, series, type, mode, stage) VALUES (?, 'BO3', 'SOLO', 'SINGLE_ELIMINATION', 'NONE')",
                    (sid,),
                )

                # registrations.json
                reg = _read_json(child / "registrations.json")
                for tid, team in (reg.get("teams") or {}).items():
                    c.execute(
                        "INSERT OR REPLACE INTO teams "
                        "(season_id, id, captain, status, thread_id, invitation_message_id, "
                        "expires_at, declined_json, role_id, reminders_sent, last_reminded_at, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            sid,
                            str(tid),
                            str(team.get("captain") or ""),
                            str(team.get("status") or "IN_INVITATION"),
                            int(team.get("thread_id") or 0),
                            int(team.get("invitation_message_id") or 0),
                            float(team.get("expires_at") or 0.0),
                            json.dumps(team.get("declined") or {}),
                            int(team.get("role_id") or 0),
                            int(team.get("reminders_sent") or 0),
                            float(team.get("last_reminded_at") or 0.0),
                            str(team.get("created_at") or ""),
                        ),
                    )
                    counts["teams"] = counts.get("teams", 0) + 1
                    for m in team.get("members") or []:
                        c.execute(
                            "INSERT OR REPLACE INTO team_members "
                            "(season_id, team_id, discord_id, account_id, device_uuid, accepted, "
                            "invited_at, role, uuid_history_json, pending_uuid, pending_at, last_rejected_uuid) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                sid,
                                str(tid),
                                str(m.get("discord_id") or ""),
                                str(m.get("account_id") or ""),
                                str(m.get("device_uuid") or ""),
                                1 if m.get("accepted") else 0,
                                float(m.get("invited_at") or 0.0),
                                str(m.get("role") or "main"),
                                json.dumps(m.get("uuid_history") or []),
                                str(m.get("pending_uuid") or ""),
                                float(m.get("pending_at") or 0.0),
                                str(m.get("last_rejected_uuid") or ""),
                            ),
                        )
                        counts["team_members"] = counts.get("team_members", 0) + 1

                # waitlist.json
                wl = _read_json(child / "waitlist.json")
                c.execute("DELETE FROM waitlist WHERE season_id = ?", (sid,))
                for entry in wl.get("entries") or []:
                    c.execute(
                        "INSERT INTO waitlist (season_id, captain_discord_id, team_name, invited_member_ids_json, added_at) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (
                            sid,
                            str(entry.get("captain_discord_id") or ""),
                            str(entry.get("team_name") or ""),
                            json.dumps(entry.get("invited_member_ids") or []),
                            float(entry.get("added_at") or 0.0),
                        ),
                    )
                    counts["waitlist"] = counts.get("waitlist", 0) + 1

                # brackets.json
                bmeta = _read_json(child / "brackets.json")
                if bmeta:
                    c.execute(
                        "INSERT OR REPLACE INTO brackets_meta "
                        "(season_id, mode, started, active_rounds_json, total_rounds, status, placements_json, pending_round_start_json) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            sid,
                            str(bmeta.get("mode") or "SINGLE_ELIMINATION"),
                            1 if bmeta.get("started") else 0,
                            json.dumps(bmeta.get("active_rounds") or []),
                            int(bmeta.get("total_rounds") or 0),
                            str(bmeta.get("status") or "PENDING"),
                            json.dumps(bmeta.get("placements") or []),
                            json.dumps(bmeta.get("pending_round_start") or []),
                        ),
                    )
                    counts["brackets_meta"] = counts.get("brackets_meta", 0) + 1

                # rounds/group-stage.json + rounds/<scope>/*.json
                rounds_dir = child / "rounds"
                if rounds_dir.exists():
                    gs = _read_json(rounds_dir / "group-stage.json")
                    if gs:
                        win_per = int(gs.get("winning_teams_per_group") or 0)
                        gs_status = str(gs.get("status") or "PENDING")
                        for gid, g in (gs.get("groups") or {}).items():
                            c.execute(
                                "INSERT OR REPLACE INTO groups "
                                "(season_id, group_id, winning_teams_per_group, group_stage_status, "
                                "standings_json, standings_sorted_json, role_id) "
                                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                                (
                                    sid,
                                    str(gid),
                                    win_per,
                                    gs_status,
                                    json.dumps(g.get("standings") or []),
                                    json.dumps(g.get("standings_sorted") or []),
                                    int(g.get("role_id") or 0),
                                ),
                            )
                            counts["groups"] = counts.get("groups", 0) + 1
                            for rid, r in (g.get("rounds") or {}).items():
                                scope = f"group:{gid}"
                                c.execute(
                                    "INSERT OR REPLACE INTO rounds (season_id, scope, round_id, number, status) "
                                    "VALUES (?, ?, ?, ?, ?)",
                                    (sid, scope, str(rid), int(r.get("number") or 0), str(r.get("status") or "PENDING")),
                                )
                                counts["rounds"] = counts.get("rounds", 0) + 1
                                for mid, m in (r.get("matches") or {}).items():
                                    c.execute(
                                        "INSERT OR REPLACE INTO matches (season_id, scope, round_id, match_id, data_json, status) "
                                        "VALUES (?, ?, ?, ?, ?, ?)",
                                        (sid, scope, str(rid), str(mid), json.dumps(m), str(m.get("status") or "PENDING")),
                                    )
                                    counts["matches"] = counts.get("matches", 0) + 1

                    for sub in sorted(rounds_dir.iterdir()):
                        if not sub.is_dir():
                            continue
                        scope = sub.name
                        for rf in sorted(sub.glob("*.json")):
                            r = _read_json(rf)
                            if not r:
                                continue
                            rid = rf.stem
                            c.execute(
                                "INSERT OR REPLACE INTO rounds (season_id, scope, round_id, number, status) "
                                "VALUES (?, ?, ?, ?, ?)",
                                (sid, scope, rid, int(r.get("number") or 0), str(r.get("status") or "PENDING")),
                            )
                            counts["rounds"] = counts.get("rounds", 0) + 1
                            for mid, m in (r.get("matches") or {}).items():
                                c.execute(
                                    "INSERT OR REPLACE INTO matches (season_id, scope, round_id, match_id, data_json, status) "
                                    "VALUES (?, ?, ?, ?, ?, ?)",
                                    (sid, scope, rid, str(mid), json.dumps(m), str(m.get("status") or "PENDING")),
                                )
                                counts["matches"] = counts.get("matches", 0) + 1

                # votes.json
                votes = _read_json(child / "votes.json")
                for vid, v in (votes.get("votes") or {}).items():
                    c.execute(
                        "INSERT OR REPLACE INTO votes "
                        "(season_id, id, team_id, out_discord_id, in_discord_id, in_account_id, "
                        "requested_by, reason, created_at, closes_at, votes_json, state, message_id, channel_id) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            sid,
                            str(vid),
                            str(v.get("team_id") or ""),
                            str(v.get("out_discord_id") or ""),
                            str(v.get("in_discord_id") or ""),
                            str(v.get("in_account_id") or ""),
                            str(v.get("requested_by") or ""),
                            str(v.get("reason") or ""),
                            float(v.get("created_at") or 0.0),
                            float(v.get("closes_at") or 0.0),
                            json.dumps(v.get("votes") or {}),
                            str(v.get("state") or "OPEN"),
                            int(v.get("message_id") or 0),
                            int(v.get("channel_id") or 0),
                        ),
                    )
                    counts["votes"] = counts.get("votes", 0) + 1

                # per-season stats.json
                sstats = _read_json(child / "stats.json")
                for aid, st in (sstats or {}).items():
                    if not isinstance(st, dict):
                        continue
                    c.execute(
                        "INSERT OR REPLACE INTO stats (scope, account_id, name, score, kills, deaths, games, rank) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            sid,
                            str(aid),
                            str(st.get("name") or ""),
                            int(st.get("score") or 0),
                            int(st.get("kills") or 0),
                            int(st.get("deaths") or 0),
                            int(st.get("games") or 0),
                            int(st.get("rank") or 0),
                        ),
                    )
                    counts["stats"] = counts.get("stats", 0) + 1

                # webhooks.json -> discord_messages
                hooks = _read_json(child / "webhooks.json")
                for key, entry in (hooks or {}).items():
                    if not isinstance(entry, dict):
                        continue
                    c.execute(
                        "INSERT OR REPLACE INTO discord_messages "
                        "(season_id, kind, msg_key, channel_id, message_id, extra_json, updated_at) "
                        "VALUES (?, 'webhook', ?, 0, ?, ?, ?)",
                        (
                            sid,
                            str(key),
                            int(entry.get("message_id") or 0),
                            json.dumps({"url": entry.get("url") or ""}),
                            time.time(),
                        ),
                    )
                    counts["discord_messages"] = counts.get("discord_messages", 0) + 1

        # ---- casual stats ----
        cstats = _read_json(src / "stats" / "stats.json")
        for aid, st in (cstats or {}).items():
            if not isinstance(st, dict):
                continue
            c.execute(
                "INSERT OR REPLACE INTO stats (scope, account_id, name, score, kills, deaths, games, rank) "
                "VALUES ('casual', ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(aid),
                    str(st.get("name") or ""),
                    int(st.get("score") or 0),
                    int(st.get("kills") or 0),
                    int(st.get("deaths") or 0),
                    int(st.get("games") or 0),
                    int(st.get("rank") or 0),
                ),
            )
            counts["stats"] = counts.get("stats", 0) + 1

        # ---- tiers ----
        t_cur = _read_json(src / "tiers" / "current.json")
        if t_cur:
            c.execute(
                "INSERT OR REPLACE INTO tier_seasons (season_id, is_current, data_json) VALUES (?, 1, ?)",
                (str(t_cur.get("season_id") or "1"), json.dumps(t_cur)),
            )
            counts["tier_seasons"] = counts.get("tier_seasons", 0) + 1
        t_seasons = src / "tiers" / "seasons"
        if t_seasons.exists():
            for tf in sorted(t_seasons.glob("*.json")):
                td = _read_json(tf)
                if not td:
                    continue
                c.execute(
                    "INSERT OR REPLACE INTO tier_seasons (season_id, is_current, data_json) VALUES (?, 0, ?)",
                    (str(td.get("season_id") or tf.stem), json.dumps(td)),
                )
                counts["tier_seasons"] = counts.get("tier_seasons", 0) + 1

        # ---- roles & auth ----
        roles_data = _read_json(src / "roles" / "roles.json")
        for role_name, members in (roles_data or {}).items():
            c.execute(
                "INSERT OR REPLACE INTO roles (role_name, members_json) VALUES (?, ?)",
                (str(role_name), json.dumps(members)),
            )
            counts["roles"] = counts.get("roles", 0) + 1

        auth_data = _read_json(src / "roles" / "auth.json")
        for k, v in (auth_data or {}).items():
            c.execute(
                "INSERT OR REPLACE INTO auth_users (key, value_json) VALUES (?, ?)",
                (str(k), json.dumps(v)),
            )
            counts["auth_users"] = counts.get("auth_users", 0) + 1

        # ---- server_status ----
        status_data = _read_json(src / "server_status.json")
        if status_data:
            c.execute(
                "INSERT OR REPLACE INTO server_status (id, updated_at, data_json) VALUES (1, ?, ?)",
                (float(status_data.get("updated_at") or 0.0), json.dumps(status_data)),
            )
            counts["server_status"] = 1

        # ---- discord panels & match threads -> discord_messages ----
        mt = _read_json(src / "tournament" / "match_threads.json")
        mt_sid = str(mt.get("season_id") or "0")
        for mk, tid in (mt.get("threads") or {}).items():
            c.execute(
                "INSERT OR REPLACE INTO discord_messages "
                "(season_id, kind, msg_key, channel_id, message_id, extra_json, updated_at) "
                "VALUES (?, 'match_thread', ?, 0, ?, '{}', ?)",
                (mt_sid, str(mk), int(tid or 0), time.time()),
            )
            counts["discord_messages"] = counts.get("discord_messages", 0) + 1

        for kind, fname in (("ready_panel", "ready_panels.json"), ("bench_panel", "bench_panels.json")):
            pdata = _read_json(src / "tournament" / fname)
            for sid, entries in (pdata or {}).items():
                if not isinstance(entries, dict):
                    continue
                for key, entry in entries.items():
                    if not isinstance(entry, dict):
                        continue
                    c.execute(
                        "INSERT OR REPLACE INTO discord_messages "
                        "(season_id, kind, msg_key, channel_id, message_id, extra_json, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            str(sid),
                            kind,
                            str(key),
                            int(entry.get("channel_id") or 0),
                            int(entry.get("message_id") or 0),
                            json.dumps(entry),
                            time.time(),
                        ),
                    )
                    counts["discord_messages"] = counts.get("discord_messages", 0) + 1

        # ---- api revoked & audit ----
        revoked = _read_json(src / "api" / "revoked.json")
        if isinstance(revoked, dict):
            for jti, exp in revoked.items():
                c.execute(
                    "INSERT OR REPLACE INTO api_revoked (jti, expires_at) VALUES (?, ?)",
                    (str(jti), float(exp) if isinstance(exp, (int, float)) else 0.0),
                )
                counts["api_revoked"] = counts.get("api_revoked", 0) + 1

        audit = _read_json(src / "api" / "audit.json")
        if isinstance(audit, list):
            c.execute("DELETE FROM api_audit")
            for entry in audit:
                ts = float(entry.get("ts") or 0.0) if isinstance(entry, dict) else 0.0
                c.execute(
                    "INSERT INTO api_audit (created_at, entry_json) VALUES (?, ?)",
                    (ts, json.dumps(entry)),
                )
                counts["api_audit"] = counts.get("api_audit", 0) + 1

    print(f"[migrate] imported into {target_db}: {counts}")
    database.close_thread_conn()
    return counts


def main() -> None:
    data_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    db_path = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    migrate(data_dir, db_path)


if __name__ == "__main__":
    main()
