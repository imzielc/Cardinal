"""public reads. team members are redacted when the request is anonymous."""

import json
from pathlib import Path

from aiohttp import web

from server.enums import TournamentStage
from tiers.schema import PlayerTierSchema, Tier, TierSeasonSchema, next_tier_fields, s_tier_cutoff
from tiers.storage import SEASONS_ARCHIVE_DIR, tier_storage, tiers_enabled
from tournament import seasons as seasons_storage
from tournament.brackets import Brackets
from tournament.registration import Registration
from tournament.schema import (
    GroupStageSchema,
    MatchSchema,
    PlacementSchema,
    PlayerStatsSchema,
    SeasonSchema,
    TeamSchema,
    WaitlistEntrySchema,
)
from tournament.storage import SEASONS_DIR
from tournament.waitlist import Waitlist
from api.registry import route
from api.schema import (
    HallOfFameEntry,
    HallOfFameResponse,
    PlayerProfileResponse,
    RoundsResponse,
    SeasonDetailResponse,
    SeasonOverviewResponse,
    ServerStatusResponse,
    TeamRecordResponse,
    TierSeasonsResponse,
    TiersResponse,
)


def _clean_name(name: str) -> str:
    cleaned = "".join(ch for ch in str(name) if not ("\ue000" <= ch <= "\uf8ff")).strip()
    return cleaned or str(name)


def _is_placeholder_gs(gs: GroupStageSchema) -> bool:
    if not gs.groups:
        return True
    for g in gs.groups.values():
        for t in g.standings:
            if t and t != "Team":
                return False
        for s in g.standings_sorted:
            name = s.get("name") or s.get("id") or ""
            if name and name != "Team":
                return False
    return True


def _player_name_map(sid: str) -> dict[str, str]:
    names: dict[str, str] = {}
    for aid, p in tier_storage.get_season_snapshot().players.items():
        if p.name:
            names[aid] = _clean_name(p.name)
    stats_raw = _read_season_stats(sid)
    for aid, entry in stats_raw.items():
        if isinstance(entry, dict) and entry.get("name"):
            names[aid] = _clean_name(entry["name"])
    return names


def _season_records(sid: str) -> dict[str, dict[str, int]]:
    from server.enums import Status
    from tournament import stages

    rec: dict[str, dict[str, int]] = {}
    brackets = Brackets(sid)

    def _scan(matches_iter) -> None:
        for m in matches_iter:
            if m.is_bye or m.status != Status.COMPLETED or m.winner_idx is None:
                continue
            winner_name = m.teams[m.winner_idx].name
            for t in m.teams:
                if not t.name or t.name == "TBD":
                    continue
                entry = rec.setdefault(t.name, {"wins": 0, "losses": 0})
                if t.name == winner_name:
                    entry["wins"] += 1
                else:
                    entry["losses"] += 1

    try:
        _scan(stages.all_matches(brackets.read_stage()))
    except Exception:
        pass
    try:
        gs = brackets.read_gs()
        if not _is_placeholder_gs(gs):
            for g in gs.groups.values():
                for r in g.rounds.values():
                    _scan(r.matches.values())
    except Exception:
        pass
    return rec


def _enrich_team(team: TeamSchema, is_admin: bool, names: dict[str, str], records: dict[str, dict[str, int]]) -> dict:
    data = team.to_dict() if is_admin else team.to_public()
    for raw_m, out_m in zip(team.members, data.get("members", [])):
        if raw_m.account_id and raw_m.account_id in names:
            out_m["name"] = names[raw_m.account_id]
    r = records.get(team.id, {"wins": 0, "losses": 0})
    data["wins"] = r["wins"]
    data["losses"] = r["losses"]
    return data


def _fallback_placements(sid: str, limit: int = 16) -> list[PlacementSchema]:
    return []


def _read_season_stats(sid: str) -> dict:
    from server.db import db

    rows = db.query_all(
        "SELECT account_id, name, score, kills, deaths, games, rank "
        "FROM stats WHERE scope = ? ORDER BY rank ASC",
        (str(sid),),
    )
    if rows:
        return {
            r["account_id"]: {
                "name": r["name"],
                "score": r["score"],
                "kills": r["kills"],
                "deaths": r["deaths"],
                "games": r["games"],
                "rank": r["rank"],
            }
            for r in rows
        }
    return _read_json(SEASONS_DIR / sid / "stats.json")


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _resolve(season_id: str) -> str:
    if season_id == "active":
        sid = seasons_storage.active_season
        if not int(sid):
            raise web.HTTPNotFound(reason="No active season.")
        return sid
    if seasons_storage.get_season(season_id) is None:
        raise web.HTTPNotFound(reason="No such season.")
    return season_id


@route(
    "GET",
    "/v1/seasons",
    response=dict[str, SeasonSchema],
    query={"status": "string", "mode": "string"},
)
async def list_seasons(request: web.Request) -> web.Response:
    """All seasons, plus which one is active. Filters: ?status=, ?mode=."""
    status_filter = request.query.get("status", "").upper()
    mode_filter = request.query.get("mode", "").upper()

    db = seasons_storage.read()
    out = {}
    for sid, season in db.seasons.items():
        if status_filter and season.stage.value != status_filter:
            continue
        if mode_filter and season.mode.value != mode_filter:
            continue
        if season.team_count == 0:
            try:
                count = len(Registration(sid).read().teams)
                if count:
                    season.team_count = count
                    seasons_storage.sync_team_count(sid)
            except Exception:
                pass
        out[sid] = season.to_dict()

    return web.json_response({
        "active_season": db.active_season,
        "seasons": out,
    })


def _build_season_detail(
    sid: str,
    season: SeasonSchema,
    meta=None,
    team_count: int | None = None,
) -> dict:
    placements = None
    if season.stage == TournamentStage.COMPLETED:
        try:
            m = meta or Brackets(sid).read_meta()
            raw_p = m.placements or _fallback_placements(sid)
            placements = [p.to_dict() for p in raw_p]
        except Exception:
            placements = [p.to_dict() for p in _fallback_placements(sid)]

    count = season.team_count if team_count is None else team_count
    if count == 0:
        try:
            count = len(Registration(sid).read().teams)
            if count:
                seasons_storage.sync_team_count(sid)
        except Exception:
            pass

    active_sid = seasons_storage.active_season
    regs_open = season.stage == TournamentStage.REGISTRATION if sid == active_sid else False
    champion = season.champion
    if season.stage == TournamentStage.COMPLETED and not champion and placements:
        champion = placements[0].get("team", "")

    return SeasonDetailResponse(
        season_id=sid,
        series=season.series,
        type=season.type,
        mode=season.mode,
        stage=season.stage,
        created_at=season.created_at,
        completed_at=season.completed_at,
        participant_role_id=season.participant_role_id,
        champion=champion,
        team_count=count,
        is_active=sid == active_sid,
        registrations_open=regs_open,
        placements=placements,
    ).to_dict()


def _build_rounds(sid: str, brackets: Brackets, meta) -> dict:
    rounds = {}
    if "group-stage" in meta.active_rounds:
        try:
            gs = brackets.read_gs()
            rounds = {
                gid: {rid: rd.to_dict() for rid, rd in g.rounds.items()}
                for gid, g in gs.groups.items()
            }
        except Exception:
            pass
    else:
        try:
            stage = brackets.read_stage()
            rounds = {
                bracket: {rid: rd.to_dict() for rid, rd in rounds_dict.items()}
                for bracket, rounds_dict in stage.items()
            }
        except Exception:
            pass

    return RoundsResponse(
        season_id=sid,
        mode=meta.mode.value,
        started=meta.started,
        status=meta.status.value,
        active_rounds=list(meta.active_rounds),
        pending_round_start=list(meta.pending_round_start),
        rounds=rounds,
    ).to_dict()


def _tier_player_with_rank(players: dict[str, PlayerTierSchema], account_id: str) -> dict | None:
    target = players.get(account_id)
    if target is None:
        return None
    target_key = (target.tier != Tier.U, target.rating, target.wins)
    rank = 1 + sum(
        1
        for aid, p in players.items()
        if aid != account_id and (p.tier != Tier.U, p.rating, p.wins) > target_key
    )
    s_cutoff = s_tier_cutoff(players)
    data = target.to_dict()
    data["name"] = _clean_name(target.name)
    data["rank"] = rank
    data["win_rate"] = round((target.wins / target.games_played) * 100, 1) if target.games_played else 0.0
    data["kd"] = round(target.kills / max(1, target.deaths), 2)
    data.update(next_tier_fields(target, s_cutoff))
    return data


@route("GET", "/v1/seasons/{season_id}", response=SeasonDetailResponse)
async def season_info(request: web.Request) -> web.Response:
    """One season's info. Use 'active' for the running one."""
    sid = _resolve(request.match_info["season_id"])
    season = seasons_storage.get_season(sid)
    if season is None:
        raise web.HTTPNotFound(reason="No such season.")
    return web.json_response(_build_season_detail(sid, season))


@route(
    "GET",
    "/v1/hall-of-fame",
    response=HallOfFameResponse,
    query={"type": "string", "mode": "string"},
)
async def hall_of_fame(request: web.Request) -> web.Response:
    """Completed seasons with their final placements, newest first."""
    type_filter = request.query.get("type", "").upper()
    mode_filter = request.query.get("mode", "").upper()

    db = seasons_storage.read()
    entries = []
    for sid in sorted(db.seasons.keys(), key=int, reverse=True):
        season = db.seasons[sid]
        if season.stage != TournamentStage.COMPLETED:
            continue
        if type_filter and season.type.value != type_filter:
            continue
        if mode_filter and season.mode.value != mode_filter:
            continue

        placements = []
        try:
            meta = Brackets(sid).read_meta()
            placements = meta.placements
        except Exception:
            pass
        if not placements:
            placements = _fallback_placements(sid)
        champion = season.champion or (placements[0].team if placements else "")
        team_count = season.team_count
        if team_count == 0:
            try:
                team_count = len(Registration(sid).read().teams)
            except Exception:
                pass

        entry = HallOfFameEntry(
            season_id=sid,
            series=season.series,
            type=season.type,
            mode=season.mode,
            created_at=season.created_at,
            completed_at=season.completed_at,
            champion=champion,
            team_count=team_count,
            placements=placements,
        )
        entries.append(entry)

    resp = HallOfFameResponse(entries=entries)
    return web.json_response(resp.to_dict())


@route(
    "GET",
    "/v1/seasons/{season_id}/teams",
    response=list[TeamSchema],
    redacted=True,
)
async def season_teams(request: web.Request) -> web.Response:
    """Teams of a season. Redacted without auth, full data with auth."""
    sid = _resolve(request.match_info["season_id"])
    reg = Registration(sid).read()
    auth = request.get("auth")
    is_admin = bool(auth and auth.get("is_admin"))
    names = _player_name_map(sid)
    records = _season_records(sid)
    return web.json_response([
        _enrich_team(t, is_admin, names, records)
        for t in reg.teams.values()
    ])


@route("GET", "/v1/seasons/{season_id}/rounds", response=RoundsResponse)
async def season_rounds(request: web.Request) -> web.Response:
    """Round structure of the season's bracket."""
    sid = _resolve(request.match_info["season_id"])
    brackets = Brackets(sid)
    meta = brackets.read_meta()
    return web.json_response(_build_rounds(sid, brackets, meta))


@route(
    "GET",
    "/v1/seasons/{season_id}/matches",
    response=dict[str, MatchSchema],
)
async def season_matches(request: web.Request) -> web.Response:
    """Matches playable right now, keyed by their match key."""
    sid = _resolve(request.match_info["season_id"])
    try:
        matches = Brackets(sid).list_matches()
    except Exception:
        matches = {}
    return web.json_response({k: m.to_dict() for k, m in matches.items()})


@route(
    "GET",
    "/v1/seasons/{season_id}/group-stage",
    response=GroupStageSchema,
)
async def season_group_stage(request: web.Request) -> web.Response:
    """Group stage with standings. 404 if the season has no group stage."""
    sid = _resolve(request.match_info["season_id"])
    try:
        gs = Brackets(sid).read_gs()
    except Exception:
        raise web.HTTPNotFound(reason="No group stage for this season.")
    if _is_placeholder_gs(gs):
        raise web.HTTPNotFound(reason="No group stage for this season.")
    return web.json_response(gs.to_dict())


@route(
    "GET",
    "/v1/seasons/{season_id}/placements",
    response=list[PlacementSchema],
)
async def season_placements(request: web.Request) -> web.Response:
    """Final rankings. Derived from stats if legacy season lacks bracket placements."""
    sid = _resolve(request.match_info["season_id"])
    season = seasons_storage.get_season(sid)
    meta = Brackets(sid).read_meta()
    placements = meta.placements
    if not placements and season and season.stage == TournamentStage.COMPLETED:
        placements = _fallback_placements(sid)
    if not placements and not (season and season.stage == TournamentStage.COMPLETED):
        raise web.HTTPNotFound(reason="Tournament is not completed.")
    return web.json_response([p.to_dict() for p in placements])


@route(
    "GET",
    "/v1/seasons/{season_id}/stats",
    response=dict[str, PlayerStatsSchema],
)
async def season_stats(request: web.Request) -> web.Response:
    """Per-season player stats, keyed by account id."""
    sid = _resolve(request.match_info["season_id"])
    raw = _read_season_stats(sid)
    try:
        player_teams = Registration(sid).read().players
    except Exception:
        player_teams = {}
    for aid, entry in raw.items():
        if isinstance(entry, dict):
            if entry.get("name"):
                entry["name"] = _clean_name(entry["name"])
            if aid in player_teams:
                entry["team"] = player_teams[aid]
    return web.json_response(raw)


@route(
    "GET",
    "/v1/seasons/{season_id}/waitlist",
    response=list[WaitlistEntrySchema],
)
async def season_waitlist(request: web.Request) -> web.Response:
    """Teams queued for the season."""
    sid = _resolve(request.match_info["season_id"])
    try:
        entries = Waitlist(sid).read().entries
    except Exception:
        entries = []
    return web.json_response([e.to_dict() for e in entries])


def _format_tier_players(
    players: dict[str, PlayerTierSchema],
    tier_filter: str = "",
    search: str = "",
    limit: int = 0,
) -> list[dict]:
    ordered = sorted(
        players.values(),
        key=lambda p: (p.tier != Tier.U, p.rating, p.wins),
        reverse=True,
    )
    s_cutoff = s_tier_cutoff(players)
    out = []
    for idx, p in enumerate(ordered, start=1):
        if tier_filter and str(p.tier).upper() != tier_filter:
            continue
        clean = _clean_name(p.name)
        if search and search not in clean.lower() and search not in p.tag.lower() and search not in p.account_id.lower():
            continue
        d = p.to_dict()
        d["name"] = clean
        d["rank"] = idx
        d["win_rate"] = round((p.wins / p.games_played) * 100, 1) if p.games_played else 0.0
        d["kd"] = round(p.kills / max(1, p.deaths), 2)
        d.update(next_tier_fields(p, s_cutoff))
        out.append(d)
        if limit > 0 and len(out) >= limit:
            break
    return out


@route(
    "GET",
    "/v1/tiers",
    response=TiersResponse,
    query={"limit": "integer", "tier": "string", "search": "string"},
)
async def tiers_leaderboard(request: web.Request) -> web.Response:
    """Active tier season and ranked leaderboard."""
    snap = tier_storage.get_season_snapshot()
    raw_limit = request.query.get("limit")
    limit = 0
    if raw_limit:
        try:
            limit = max(0, int(raw_limit))
        except ValueError:
            limit = 0
    tier_filter = request.query.get("tier", "").strip().upper()
    search = request.query.get("search", "").strip().lower()
    resp = TiersResponse(
        season_id=snap.season_id,
        started_at=snap.started_at,
        ends_at=snap.ends_at,
        enabled=tiers_enabled(),
        players=_format_tier_players(snap.players, tier_filter, search, limit),
    )
    return web.json_response(resp.to_dict())


@route("GET", "/v1/tiers/seasons", response=TierSeasonsResponse)
async def tier_seasons_list(request: web.Request) -> web.Response:
    """Lists active and archived 2-month tier seasons."""
    active = tier_storage.get_season_snapshot()
    items = [{
        "season_id": active.season_id,
        "started_at": active.started_at,
        "ends_at": active.ends_at,
        "player_count": len(active.players),
        "is_active": True,
    }]
    if SEASONS_ARCHIVE_DIR.exists():
        for path in sorted(SEASONS_ARCHIVE_DIR.glob("*.json"), reverse=True):
            try:
                snap = TierSeasonSchema.from_dict(_read_json(path))
                if snap.season_id and snap.season_id != active.season_id:
                    items.append({
                        "season_id": snap.season_id,
                        "started_at": snap.started_at,
                        "ends_at": snap.ends_at,
                        "player_count": len(snap.players),
                        "is_active": False,
                    })
            except Exception:
                continue
    resp = TierSeasonsResponse(active_season=active.season_id, seasons=items)
    return web.json_response(resp.to_dict())


@route("GET", "/v1/tiers/seasons/{season_id}", response=TiersResponse)
async def tier_season_detail(request: web.Request) -> web.Response:
    """Archived or active tier season leaderboard."""
    sid = request.match_info["season_id"]
    active = tier_storage.get_season_snapshot()
    if sid == "active" or sid == active.season_id:
        snap = active
    else:
        path = SEASONS_ARCHIVE_DIR / f"{sid}.json"
        if not path.exists():
            raise web.HTTPNotFound(reason="Tier season not found.")
        snap = TierSeasonSchema.from_dict(_read_json(path))
    resp = TiersResponse(
        season_id=snap.season_id,
        started_at=snap.started_at,
        ends_at=snap.ends_at,
        enabled=tiers_enabled(),
        players=_format_tier_players(snap.players),
    )
    return web.json_response(resp.to_dict())


@route("GET", "/v1/tiers/{account_id}", response=PlayerTierSchema)
async def tier_player(request: web.Request) -> web.Response:
    """Single player tier record for the active tier season."""
    account_id = request.match_info["account_id"]
    snap = tier_storage.get_season_snapshot()
    data = _tier_player_with_rank(snap.players, account_id)
    if data is None:
        raise web.HTTPNotFound(reason="No tier record for this account.")
    return web.json_response(data)


@route("GET", "/v1/seasons/{season_id}/overview", response=SeasonOverviewResponse)
async def season_overview(request: web.Request) -> web.Response:
    """Aggregated season snapshot in one call for the frontend."""
    sid = _resolve(request.match_info["season_id"])
    season = seasons_storage.get_season(sid)
    if season is None:
        raise web.HTTPNotFound(reason="No such season.")
    auth = request.get("auth")
    is_admin = bool(auth and auth.get("is_admin"))

    brackets = Brackets(sid)
    meta = brackets.read_meta()
    names = _player_name_map(sid)
    records = _season_records(sid)
    try:
        reg = Registration(sid).read()
        teams = [_enrich_team(t, is_admin, names, records) for t in reg.teams.values()]
        player_teams = reg.players
    except Exception:
        teams = []
        player_teams = {}
    try:
        gs = brackets.read_gs()
        gs_dict = gs.to_dict() if not _is_placeholder_gs(gs) else None
    except Exception:
        gs_dict = None
    placements = meta.placements or (_fallback_placements(sid) if season.stage == TournamentStage.COMPLETED else [])
    stats_raw = _read_season_stats(sid)
    for aid, entry in stats_raw.items():
        if isinstance(entry, dict):
            if entry.get("name"):
                entry["name"] = _clean_name(entry["name"])
            if aid in player_teams:
                entry["team"] = player_teams[aid]
    try:
        waitlist = [e.to_dict() for e in Waitlist(sid).read().entries]
    except Exception:
        waitlist = []

    rounds_data = _build_rounds(sid, brackets, meta)
    detail_data = _build_season_detail(sid, season, meta=meta, team_count=len(teams))

    resp = SeasonOverviewResponse(
        season=detail_data,
        teams=teams,
        rounds=rounds_data,
        group_stage=gs_dict,
        placements=[p.to_dict() for p in placements],
        stats=stats_raw,
        waitlist=waitlist,
    )
    return web.json_response(resp.to_dict())


@route("GET", "/v1/server/status", response=ServerStatusResponse)
async def server_status(request: web.Request) -> web.Response:
    """Compact live status summary for the website header/home."""
    from server.status import server_status_store

    snap = tier_storage.get_season_snapshot()
    ranked = sum(1 for p in snap.players.values() if p.tier != Tier.U)
    live = server_status_store.snapshot()
    active_t = seasons_storage.active_season if int(seasons_storage.active_season) else ""
    resp = ServerStatusResponse(
        online=live["online"],
        active_tournament=active_t,
        tiers_enabled=tiers_enabled(),
        active_tier_season=snap.season_id,
        ranked_players=ranked,
        party_name=live["party_name"],
        max_players=live["max_players"],
        player_count=live["player_count"],
        players=live["players"],
        map=live["map"],
        mode=live["mode"],
        active_match=live["active_match"],
        updated_at=live["updated_at"],
    )
    return web.json_response(resp.to_dict())


@route("GET", "/v1/players/{account_id}", response=PlayerProfileResponse)
async def player_profile(request: web.Request) -> web.Response:
    """Unified player profile combining active tier and tournament history."""
    account_id = request.match_info["account_id"]
    snap = tier_storage.get_season_snapshot()
    tier_obj = snap.players.get(account_id)
    tier_dict = None
    best_name = ""
    best_tag = ""

    if tier_obj is not None:
        tier_dict = _tier_player_with_rank(snap.players, account_id)
        best_name = _clean_name(tier_obj.name)
        best_tag = tier_obj.tag

    tournaments: list[dict] = []
    all_seasons = seasons_storage.read().seasons
    for sid, season in sorted(
        all_seasons.items(),
        key=lambda item: int(item[0]) if item[0].isdigit() else 0,
        reverse=True,
    ):
        stats_raw = _read_season_stats(sid)
        st = stats_raw.get(account_id)
        team_name = None
        try:
            team_name = Registration(sid).read().players.get(account_id)
        except Exception:
            pass
        if not team_name:
            continue

        placement = None
        try:
            meta = Brackets(sid).read_meta()
            pl = meta.placements or (_fallback_placements(sid) if season.stage == TournamentStage.COMPLETED else [])
            match_key = team_name or (st.get("name") if st else "")
            if match_key:
                clean_key = _clean_name(match_key)
                placement = next(
                    (p.rank for p in pl if _clean_name(p.team) == clean_key),
                    None,
                )
        except Exception:
            pass

        clean_st = None
        if isinstance(st, dict):
            clean_st = dict(st)
            if clean_st.get("name"):
                clean_st["name"] = _clean_name(clean_st["name"])
                if not best_name:
                    best_name = clean_st["name"]

        tournaments.append({
            "season_id": sid,
            "stage": season.stage,
            "type": season.type,
            "mode": season.mode,
            "team": team_name,
            "placement": placement,
            "stats": clean_st,
        })

    if tier_dict is None and not tournaments:
        raise web.HTTPNotFound(reason="Player not found.")

    resp = PlayerProfileResponse(
        account_id=account_id,
        name=best_name or account_id,
        tag=best_tag,
        tier_season=snap.season_id,
        tier=tier_dict,
        tournaments=tournaments,
    )
    return web.json_response(resp.to_dict())


@route("GET", "/v1/seasons/{season_id}/teams/{team_id}", response=TeamSchema)
async def season_team_detail(request: web.Request) -> web.Response:
    """Single team detail in a season (private fields redacted)."""
    sid = _resolve(request.match_info["season_id"])
    team_id = request.match_info["team_id"]
    team = Registration(sid).get_team(team_id)
    if team is None:
        raise web.HTTPNotFound(reason="Team not found.")
    auth = request.get("auth")
    is_admin = bool(auth and auth.get("is_admin"))
    return web.json_response(
        _enrich_team(team, is_admin, _player_name_map(sid), _season_records(sid))
    )


@route("GET", "/v1/seasons/{season_id}/teams/{team_id}/record", response=TeamRecordResponse)
async def season_team_record(request: web.Request) -> web.Response:
    """W/L record across completed matches for a team in a season."""
    from server.enums import Status
    from tournament import stages

    sid = _resolve(request.match_info["season_id"])
    team_id = request.match_info["team_id"]
    brackets = Brackets(sid)
    wins = 0
    losses = 0
    history: list[dict] = []

    def _scan(matches_iter) -> None:
        nonlocal wins, losses
        for m in matches_iter:
            if m.is_bye or m.status != Status.COMPLETED or m.winner_idx is None:
                continue
            names = [t.name for t in m.teams]
            if team_id not in names:
                continue
            won = m.teams[m.winner_idx].name == team_id
            if won:
                wins += 1
            else:
                losses += 1
            history.append({
                "key": stages.match_key(m) if m.bracket else f"{m.group_id}-{m.round_id}-{m.match_id}",
                "team1": names[0] if len(names) > 0 else "",
                "team2": names[1] if len(names) > 1 else "",
                "winner": m.teams[m.winner_idx].name,
                "status": m.status.value,
                "opponent": next((n for n in names if n != team_id), ""),
                "won": won,
                "series": [t.series for t in m.teams],
                "score": [t.score for t in m.teams],
            })

    try:
        _scan(stages.all_matches(brackets.read_stage()))
    except Exception:
        pass
    try:
        gs = brackets.read_gs()
        if not _is_placeholder_gs(gs):
            for g in gs.groups.values():
                for r in g.rounds.values():
                    _scan(r.matches.values())
    except Exception:
        pass

    resp = TeamRecordResponse(team_id=team_id, wins=wins, losses=losses, matches=history)
    return web.json_response(resp.to_dict())
