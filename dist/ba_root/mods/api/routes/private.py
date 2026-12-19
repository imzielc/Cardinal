"""auth-gated routes: private reads and mutations."""

from aiohttp import web

from tournament import seasons
from tournament.brackets import Brackets
from tournament.link import link as link_storage
from tournament.registration import Registration
from api.audit import audit
from api.auth import require_admin
from api.registry import route
from api.schema import LinksResponse, OkResponse, UuidUpdateRequest, WinResponse


def _actor(request: web.Request) -> str:
    return str((request.get("auth") or {}).get("sub") or "?")


def _resolve(season_id: str) -> str:
    if season_id == "active":
        sid = seasons.active_season
        if not int(sid):
            raise web.HTTPNotFound(reason="No active season.")
        return sid
    if seasons.get_season(season_id) is None:
        raise web.HTTPNotFound(reason="No such season.")
    return season_id


@route("GET", "/v1/admin/links", response=LinksResponse, auth="required")
async def admin_links(request: web.Request) -> web.Response:
    """Every discord<->account link, plus the pending code count."""
    require_admin(request)
    db = link_storage.read()
    resp = LinksResponse(
        links=dict(db.links),
        pending_codes=len(db.codes),
    )
    return web.json_response(resp.to_dict())


@route(
    "POST",
    "/v1/seasons/{season_id}/matches/{match_key}/win/{team_idx}",
    response=WinResponse,
    auth="required",
    params={"team_idx": "1 | 2"},
)
async def give_win(request: web.Request) -> web.Response:
    """Awards the win to team 1 or 2 of a match."""
    require_admin(request)
    sid = _resolve(request.match_info["season_id"])
    try:
        match_key = request.match_info["match_key"]
        team_idx = int(request.match_info["team_idx"])
    except (KeyError, ValueError):
        return web.json_response({"error": "bad_request"}, status=400)

    ok, message, match = Brackets(sid).give_win_by_key(match_key, team_idx)
    if not ok:
        return web.json_response({"error": "failed", "message": message}, status=400)

    audit.log(
        _actor(request),
        "give_win",
        {"season": sid, "match": match_key, "team": team_idx, "result": message},
    )
    
    resp = WinResponse(
        ok=True,
        message=message,
        match=match.to_dict() if match else None,
    )
    return web.json_response(resp.to_dict())


@route(
    "POST",
    "/v1/seasons/{season_id}/players/{discord_id}/uuid",
    response=OkResponse,
    auth="required",
    body=UuidUpdateRequest,
)
async def change_uuid(request: web.Request) -> web.Response:
    """Updates the device uuid of a registered player."""
    require_admin(request)
    sid = _resolve(request.match_info["season_id"])
    discord_id = str(request.match_info["discord_id"])

    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return web.json_response({"error": "bad_request"}, status=400)
    new_uuid = str(body.get("uuid") or "").strip()
    if not new_uuid:
        return web.json_response({"error": "missing_uuid"}, status=400)

    ok = Registration(sid).change_uuid(discord_id=discord_id, new_uuid=new_uuid)
    if not ok:
        return web.json_response({"error": "not_found"}, status=404)

    audit.log(
        _actor(request),
        "change_uuid",
        {"season": sid, "discord_id": discord_id},
    )
    
    resp = OkResponse(ok=True)
    return web.json_response(resp.to_dict())


@route("POST", "/v1/admin/restart", response=OkResponse, auth="required")
async def restart_api(request: web.Request) -> web.Response:
    """Schedules a clean self-restart of the API process."""
    import sys

    require_admin(request)
    main_mod = sys.modules.get("__main__")
    fn = getattr(main_mod, "request_reload", None)
    if fn is None:
        from api.main import request_reload as fn

    audit.log(_actor(request), "restart_api", {})
    fn(delay=0.3)
    return web.json_response(OkResponse(ok=True).to_dict())
