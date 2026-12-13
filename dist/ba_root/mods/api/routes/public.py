"""public reads. team members are redacted when the request is anonymous."""

import json
from pathlib import Path

from aiohttp import web

from server.enums import TournamentStage
from tiers.schema import PlayerTierSchema, Tier
from tiers.storage import tier_storage, tiers_enabled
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
    RoundsResponse,
    SeasonDetailResponse,
    TeamRecordResponse,
    TiersResponse,
)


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
        out[sid] = season.to_dict()

    return web.json_response({
        "active_season": db.active_season,
        "seasons": out,
    })


@route("GET", "/v1/seasons/{season_id}", response=SeasonDetailResponse)
async def season_info(request: web.Request) -> web.Response:
    """One season's info. Use 'active' for the running one."""
    sid = _resolve(request.match_info["season_id"])
    season = seasons_storage.get_season(sid)
    if season is None:
        raise web.HTTPNotFound(reason="No such season.")

    placements = None
    if season.stage == TournamentStage.COMPLETED:
        try:
            meta = Brackets(sid).read_meta()
            placements = [p.to_dict() for p in meta.placements]
        except Exception:
            pass

    regs_open = (
        season.stage == TournamentStage.REGISTRATION
        if sid == seasons_storage.active_season
        else False
    )

    resp = SeasonDetailResponse(
        season_id=sid,
        series=season.series,
        type=season.type,
        mode=season.mode,
        stage=season.stage,
        created_at=season.created_at,
        completed_at=season.completed_at,
        participant_role_id=season.participant_role_id,
        champion=season.champion,
        team_count=season.team_count,
        is_active=sid == seasons_storage.active_season,
        registrations_open=regs_open,
        placements=placements,
    )
    return web.json_response(resp.to_dict())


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

        entry = HallOfFameEntry(
            season_id=sid,
            series=season.series,
            type=season.type,
            mode=season.mode,
            created_at=season.created_at,
            completed_at=season.completed_at,
            champion=season.champion,
            team_count=season.team_count,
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
    return web.json_response([
        t.to_dict() if auth and auth.get("is_admin") else t.to_public()
        for t in reg.teams.values()
    ])


@route("GET", "/v1/seasons/{season_id}/rounds", response=RoundsResponse)
async def season_rounds(request: web.Request) -> web.Response:
    """Round structure of the season's bracket."""
    sid = _resolve(request.match_info["season_id"])
    brackets = Brackets(sid)
    meta = brackets.read_meta()
    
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
    
    resp = RoundsResponse(
        season_id=sid,
        mode=meta.mode.value,
        started=meta.started,
        status=meta.status.value,
        active_rounds=list(meta.active_rounds),
        pending_round_start=list(meta.pending_round_start),
        rounds=rounds,
    )
    return web.json_response(resp.to_dict())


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
    if not gs.groups:
        raise web.HTTPNotFound(reason="No group stage for this season.")
    return web.json_response(gs.to_dict())


@route(
    "GET",
    "/v1/seasons/{season_id}/placements",
    response=list[PlacementSchema],
)
async def season_placements(request: web.Request) -> web.Response:
    """Final rankings. 404 until the tournament completes."""
    sid = _resolve(request.match_info["season_id"])
    meta = Brackets(sid).read_meta()
    if not meta.placements:
        raise web.HTTPNotFound(reason="Tournament is not completed.")
    return web.json_response([p.to_dict() for p in meta.placements])


@route(
    "GET",
    "/v1/seasons/{season_id}/stats",
    response=dict[str, PlayerStatsSchema],
)
async def season_stats(request: web.Request) -> web.Response:
    """Per-season player stats, keyed by account id."""
    sid = _resolve(request.match_info["season_id"])
    return web.json_response(_read_json(SEASONS_DIR / sid / "stats.json"))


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


@route("GET", "/v1/tiers", response=TiersResponse, query={"limit": "integer"})
async def tiers_leaderboard(request: web.Request) -> web.Response:
    """Active tier season and ranked leaderboard."""
    snap = tier_storage.get_season_snapshot()
    ordered = sorted(
        snap.players.values(),
        key=lambda p: (p.tier != Tier.U, p.rating, p.wins),
        reverse=True,
    )
    raw_limit = request.query.get("limit")
    if raw_limit:
        try:
            limit = int(raw_limit)
            if limit > 0:
                ordered = ordered[:limit]
        except ValueError:
            pass
    resp = TiersResponse(
        season_id=snap.season_id,
        started_at=snap.started_at,
        ends_at=snap.ends_at,
        enabled=tiers_enabled(),
        players=[p.to_dict() for p in ordered],
    )
    return web.json_response(resp.to_dict())


@route("GET", "/v1/tiers/{account_id}", response=PlayerTierSchema)
async def tier_player(request: web.Request) -> web.Response:
    """Single player tier record for the active tier season."""
    account_id = request.match_info["account_id"]
    player = tier_storage.get_player(account_id)
    if player is None:
        raise web.HTTPNotFound(reason="No tier record for this account.")
    return web.json_response(player.to_dict())


@route("GET", "/v1/seasons/{season_id}/teams/{team_id}", response=TeamSchema)
async def season_team_detail(request: web.Request) -> web.Response:
    """Single team detail in a season (private fields redacted)."""
    sid = _resolve(request.match_info["season_id"])
    team_id = request.match_info["team_id"]
    team = Registration(sid).get_team(team_id)
    if team is None:
        raise web.HTTPNotFound(reason="Team not found.")
    return web.json_response(team.to_public())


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
        for g in gs.groups.values():
            for r in g.rounds.values():
                _scan(r.matches.values())
    except Exception:
        pass

    resp = TeamRecordResponse(team_id=team_id, wins=wins, losses=losses, matches=history)
    return web.json_response(resp.to_dict())
