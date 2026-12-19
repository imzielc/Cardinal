"""read-only adapter for legacy Season 1 flat round files (group-stage + main-stage)."""

from __future__ import annotations

import json
from pathlib import Path

from server.enums import Status
from tournament.schema import PlacementSchema

_KNOCKOUT_FILES = [
    ("round-of-16", 1, "Round of 16"),
    ("quarter-finals", 2, "Quarter-Finals"),
    ("semi-finals", 3, "Semi-Finals"),
    ("finals", 4, "Final"),
]


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _is_legacy_match(obj) -> bool:
    return isinstance(obj, dict) and "team1" in obj and "team2" in obj


def _to_modern_match(
    m: dict,
    match_id: str,
    round_id: str,
    bracket: str | None,
    group_id: str | None,
    label: str = "",
) -> dict:
    t1 = str(m.get("team1") or "")
    t2 = str(m.get("team2") or "")
    s1 = int(m.get("score1") or 0)
    s2 = int(m.get("score2") or 0)
    winner = m.get("winner")
    winner_idx = 0 if winner == t1 else (1 if winner == t2 else None)
    loser_idx = (1 - winner_idx) if winner_idx is not None else None
    status = str(m.get("status") or ("COMPLETED" if winner_idx is not None else "PENDING"))
    return {
        "match_id": match_id,
        "teams": [
            {"idx": 0, "name": t1, "score": s1, "series": 1 if winner_idx == 0 else 0, "source": None, "bye": False},
            {"idx": 1, "name": t2, "score": s2, "series": 1 if winner_idx == 1 else 0, "source": None, "bye": False},
        ],
        "status": status,
        "winner_idx": winner_idx,
        "loser_idx": loser_idx,
        "group_id": group_id,
        "round_id": round_id,
        "last_scores": [s1, s2],
        "bracket": bracket,
        "is_bye": False,
        "label": label,
        "bench_activations": {},
        "mvp": "",
        "box_score": [],
        "deadline_at": 0.0,
        "deadline_warned": False,
        "deadline_notified": False,
    }


def has_legacy_main_stage(season_dir: Path) -> bool:
    rounds_dir = season_dir / "rounds"
    for slug, _, _ in _KNOCKOUT_FILES:
        data = _read(rounds_dir / f"{slug}.json")
        matches = data.get("matches") or {}
        if any(_is_legacy_match(v) for v in matches.values()):
            return True
    return False


def has_legacy_group_stage(season_dir: Path) -> bool:
    data = _read(season_dir / "rounds" / "group-stage.json")
    groups = data.get("groups") or {}
    for g in groups.values():
        for r in (g.get("rounds") or {}).values():
            if any(_is_legacy_match(v) for v in (r.get("matches") or {}).values()):
                return True
    return False


def load_legacy_main_stage(season_dir: Path) -> dict:
    """returns {"main-stage": {slug: RoundSchema-like dict}}."""
    rounds_dir = season_dir / "rounds"
    stage_rounds: dict[str, dict] = {}
    for slug, num, default_label in _KNOCKOUT_FILES:
        data = _read(rounds_dir / f"{slug}.json")
        raw_matches = data.get("matches") or {}
        if not any(_is_legacy_match(v) for v in raw_matches.values()):
            continue
        matches: dict[str, dict] = {}
        for mid, m in raw_matches.items():
            if not _is_legacy_match(m):
                continue
            label = "3rd Place" if mid == "THIRD_PLACE" else default_label
            matches[mid] = _to_modern_match(
                m, mid, slug, bracket="main-stage", group_id=None, label=label
            )
        stage_rounds[slug] = {
            "matches": matches,
            "number": num,
            "status": str(data.get("status") or Status.COMPLETED.value),
        }
    return {"main-stage": stage_rounds} if stage_rounds else {}


def load_legacy_group_stage(season_dir: Path) -> dict | None:
    """returns GroupStageSchema-like dict with computed standings."""
    data = _read(season_dir / "rounds" / "group-stage.json")
    raw_groups = data.get("groups") or {}
    if not raw_groups:
        return None

    groups_out: dict[str, dict] = {}
    found_any = False
    for gid, g in raw_groups.items():
        raw_rounds = g.get("rounds") or {}
        team_stats: dict[str, dict] = {}
        rounds_out: dict[str, dict] = {}

        def _round_num(name: str) -> int:
            digits = "".join(ch for ch in name if ch.isdigit())
            return int(digits) if digits else 0

        for rname in sorted(raw_rounds.keys(), key=_round_num):
            r = raw_rounds[rname]
            raw_matches = r.get("matches") or {}
            matches_out: dict[str, dict] = {}
            for mid, m in raw_matches.items():
                if not _is_legacy_match(m):
                    continue
                found_any = True
                mod = _to_modern_match(m, mid, rname, bracket=None, group_id=gid)
                matches_out[mid] = mod
                t1, t2 = m["team1"], m["team2"]
                s1, s2 = int(m.get("score1") or 0), int(m.get("score2") or 0)
                w = m.get("winner")
                for tname, sf, sa in ((t1, s1, s2), (t2, s2, s1)):
                    st = team_stats.setdefault(
                        tname,
                        {
                            "id": tname,
                            "name": tname,
                            "played": 0,
                            "wins": 0,
                            "losses": 0,
                            "draws": 0,
                            "points": 0,
                            "score_for": 0,
                            "score_against": 0,
                            "diff": 0,
                        },
                    )
                    if w:
                        st["played"] += 1
                        st["score_for"] += sf
                        st["score_against"] += sa
                        st["diff"] = st["score_for"] - st["score_against"]
                        if w == tname:
                            st["wins"] += 1
                            st["points"] += 2
                        else:
                            st["losses"] += 1
            if matches_out:
                rounds_out[rname] = {
                    "matches": matches_out,
                    "number": _round_num(rname),
                    "status": str(r.get("status") or Status.COMPLETED.value),
                }

        standings_sorted = sorted(
            team_stats.values(),
            key=lambda s: (s["points"], s["wins"], s["diff"], s["score_for"]),
            reverse=True,
        )
        groups_out[gid] = {
            "standings": [s["id"] for s in standings_sorted],
            "rounds": rounds_out,
            "standings_sorted": standings_sorted,
            "role_id": 0,
        }

    if not found_any:
        return None
    return {
        "status": str(data.get("status") or Status.COMPLETED.value),
        "groups": groups_out,
        "winning_teams_per_group": 4,
    }


def load_legacy_placements(season_dir: Path) -> list[PlacementSchema]:
    """derives final placements from finals, quarter-finals, and round-of-16."""
    rounds_dir = season_dir / "rounds"
    placements: list[PlacementSchema] = []
    seen: set[str] = set()

    def _add(rank: int, name: str | None) -> None:
        if name and name not in seen:
            seen.add(name)
            placements.append(PlacementSchema(rank=rank, team=name))

    finals = _read(rounds_dir / "finals.json").get("matches") or {}
    f = finals.get("FINALS") or {}
    _add(1, f.get("winner"))
    _add(2, f.get("loser"))
    tp = finals.get("THIRD_PLACE") or {}
    _add(3, tp.get("winner"))
    _add(4, tp.get("loser"))

    for slug, rank in (("quarter-finals", 5), ("round-of-16", 9)):
        matches = _read(rounds_dir / f"{slug}.json").get("matches") or {}
        for m in matches.values():
            if _is_legacy_match(m):
                _add(rank, m.get("loser"))

    return placements


def load_legacy_matches(season_dir: Path) -> list[dict]:
    """flat list of all legacy matches (group stage + main stage) for records."""
    out: list[dict] = []
    gs = load_legacy_group_stage(season_dir)
    if gs:
        for g in gs["groups"].values():
            for r in g["rounds"].values():
                for m in r["matches"].values():
                    out.append(m)
    ms = load_legacy_main_stage(season_dir)
    for rounds in ms.values():
        for r in rounds.values():
            for m in r["matches"].values():
                out.append(m)
    return out


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=4), encoding="utf-8")
    tmp.replace(path)


def migrate_legacy_season(season_dir: Path) -> bool:
    """converts a legacy flat season directory to modern schema format once.

    originals are copied to season_dir/legacy_backup/ before any write.
    returns True if a migration was performed, False if already modern.
    """
    import shutil

    brackets_path = season_dir / "brackets.json"
    meta = _read(brackets_path)
    if "mode" in meta and "placements" in meta:
        return False

    has_ms = has_legacy_main_stage(season_dir)
    has_gs = has_legacy_group_stage(season_dir)
    if not has_ms and not has_gs:
        return False

    backup_dir = season_dir / "legacy_backup"
    if not backup_dir.exists():
        backup_dir.mkdir(parents=True, exist_ok=True)
        for rel in ("brackets.json", "registrations.json"):
            src = season_dir / rel
            if src.exists():
                shutil.copy2(src, backup_dir / rel)
        rounds_dir = season_dir / "rounds"
        if rounds_dir.exists():
            shutil.copytree(rounds_dir, backup_dir / "rounds", dirs_exist_ok=True)

    # compute placements BEFORE removing old flat knockout files
    placements = load_legacy_placements(season_dir)

    # write modern group-stage.json
    if has_gs:
        gs = load_legacy_group_stage(season_dir)
        if gs is not None:
            _write_json(season_dir / "rounds" / "group-stage.json", gs)

    # write modern rounds/main-stage/*.json and remove old flat knockout files
    if has_ms:
        ms = load_legacy_main_stage(season_dir)
        for slug, round_data in (ms.get("main-stage") or {}).items():
            _write_json(season_dir / "rounds" / "main-stage" / f"{slug}.json", round_data)
            old_file = season_dir / "rounds" / f"{slug}.json"
            if old_file.exists():
                old_file.unlink()

    # write modern brackets.json
    new_meta = {
        "mode": "SINGLE_ELIMINATION",
        "started": True,
        "active_rounds": [],
        "total_rounds": int(meta.get("total_rounds") or 5),
        "status": "COMPLETED",
        "placements": [p.to_dict() for p in placements],
        "pending_round_start": [],
    }
    _write_json(brackets_path, new_meta)

    # normalize legacy VERIFIED/UNVERIFIED team status in registrations.json
    reg_path = season_dir / "registrations.json"
    if reg_path.exists():
        reg = _read(reg_path)
        changed = False
        for team in (reg.get("teams") or {}).values():
            st = team.get("status")
            if st == "VERIFIED":
                team["status"] = "REGISTERED"
                changed = True
            elif st == "UNVERIFIED":
                team["status"] = "IN_INVITATION"
                changed = True
        if changed:
            _write_json(reg_path, reg)

    print(f"[api] migrated legacy season {season_dir.name} to modern format")
    return True


def _placements_from_modern_main_stage(season_dir: Path) -> list[PlacementSchema]:
    """repairs empty placements on an already-migrated single-elim season."""
    ms_dir = season_dir / "rounds" / "main-stage"
    if not ms_dir.exists():
        return []
    placements: list[PlacementSchema] = []
    seen: set[str] = set()

    def _add(rank: int, name: str | None) -> None:
        if name and name not in seen:
            seen.add(name)
            placements.append(PlacementSchema(rank=rank, team=name))

    def _wl(match: dict) -> tuple[str | None, str | None]:
        wi = match.get("winner_idx")
        teams = match.get("teams") or []
        if wi is None or len(teams) < 2:
            return None, None
        return teams[wi].get("name"), teams[1 - wi].get("name")

    finals = (_read(ms_dir / "finals.json").get("matches") or {})
    w, l = _wl(finals.get("FINALS") or {})
    _add(1, w)
    _add(2, l)
    w3, l3 = _wl(finals.get("THIRD_PLACE") or {})
    _add(3, w3)
    _add(4, l3)

    for slug, rank in (("quarter-finals", 5), ("round-of-16", 9)):
        matches = (_read(ms_dir / f"{slug}.json").get("matches") or {})
        for m in matches.values():
            _, loser = _wl(m)
            _add(rank, loser)
    return placements


def migrate_all_seasons(seasons_dir: Path | None = None) -> int:
    """runs one-time migration across all numeric season folders."""
    from tournament.storage import SEASONS_DIR

    root = seasons_dir or SEASONS_DIR
    if not root.exists():
        return 0
    migrated = 0
    seasons_path = root / "seasons.json"
    seasons_data = _read(seasons_path) if seasons_path.exists() else {}
    seasons_map = seasons_data.get("seasons") or {}
    meta_changed = False

    for child in sorted(root.iterdir()):
        if not child.is_dir() or not child.name.isdigit():
            continue
        try:
            did_migrate = migrate_legacy_season(child)
            if did_migrate:
                migrated += 1
            sid = child.name
            if sid in seasons_map:
                entry = seasons_map[sid]
                bmeta = _read(child / "brackets.json")
                pl = bmeta.get("placements") or []
                if not pl and bmeta.get("status") == "COMPLETED":
                    repaired = _placements_from_modern_main_stage(child)
                    if repaired:
                        pl = [p.to_dict() for p in repaired]
                        bmeta["placements"] = pl
                        _write_json(child / "brackets.json", bmeta)
                        print(f"[api] repaired placements for season {sid}")
                if pl and (did_migrate or not entry.get("champion") or entry.get("champion") != pl[0].get("team", "")):
                    if entry.get("stage") == "COMPLETED":
                        entry["champion"] = pl[0].get("team", "")
                        meta_changed = True
                reg = _read(child / "registrations.json")
                count = len(reg.get("teams") or {})
                if count and entry.get("team_count") != count:
                    entry["team_count"] = count
                    meta_changed = True
        except Exception as e:
            print(f"[api] legacy migration failed for season {child.name}: {e}")

    if meta_changed and seasons_path.exists():
        _write_json(seasons_path, seasons_data)
    return migrated


if __name__ == "__main__":
    import sys

    target = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    count = migrate_all_seasons(target)
    print(f"Migrated {count} legacy season(s).")
