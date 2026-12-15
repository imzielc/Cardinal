"""authenticated team, waitlist, and /v1/me/* endpoints."""

from aiohttp import web

from api.audit import audit
from api.registry import route
from api.schema import (
    MyTeamResponse,
    MyWaitlistResponse,
    TeamCreateRequest,
    TeamMemberRequest,
    TeamMutationResponse,
)
from server.enums import TournamentStage
from server.notify import send_event
from tournament import seasons
from tournament.link import link as link_storage
from tournament.registration import Registration
from tournament.waitlist import Waitlist


def _require_discord(request: web.Request) -> str:
    auth = request.get("auth")
    if auth is None:
        raise web.HTTPUnauthorized(reason="Authentication required.")
    did = str(auth.get("discord_id") or "")
    if not did:
        raise web.HTTPForbidden(reason="Discord login required.")
    return did


def _require_linked(request: web.Request) -> tuple[str, str]:
    did = _require_discord(request)
    aid = link_storage.account_of(did)
    if not aid:
        raise web.HTTPForbidden(reason="Link your BombSquad account first.")
    return did, aid


def _resolve(season_id: str) -> str:
    if season_id == "active":
        sid = seasons.active_season
        if not int(sid):
            raise web.HTTPNotFound(reason="No active season.")
        return sid
    if seasons.get_season(season_id) is None:
        raise web.HTTPNotFound(reason="No such season.")
    return season_id


def _actor(request: web.Request) -> str:
    return str((request.get("auth") or {}).get("sub") or "?")


def _err(message: str, status: int = 400) -> web.Response:
    return web.json_response({"error": "failed", "message": message}, status=status)


@route("GET", "/v1/me/team", response=MyTeamResponse, auth="required")
async def me_team(request: web.Request) -> web.Response:
    """Logged-in user's team in the active season, or null."""
    did = _require_discord(request)
    sid = seasons.active_season
    if not int(sid):
        return web.json_response(MyTeamResponse(active=False, season_id="", has_team=False, team=None).to_dict())
    team = Registration(sid).team_of(did)
    return web.json_response(
        MyTeamResponse(
            active=True,
            season_id=sid,
            has_team=team is not None,
            team=team.to_public() if team else None,
        ).to_dict()
    )


@route("GET", "/v1/me/waitlist", response=MyWaitlistResponse, auth="required")
async def me_waitlist(request: web.Request) -> web.Response:
    """Logged-in user's waitlist entry and position in the active season."""
    did = _require_discord(request)
    sid = seasons.active_season
    if not int(sid):
        return web.json_response(MyWaitlistResponse(active=False, season_id="", in_waitlist=False).to_dict())
    entry, pos = Waitlist(sid).entry_of(did)
    return web.json_response(
        MyWaitlistResponse(
            active=True,
            season_id=sid,
            in_waitlist=entry is not None,
            entry=entry.to_dict() if entry else None,
            position=pos,
        ).to_dict()
    )


@route(
    "POST",
    "/v1/seasons/{season_id}/teams",
    body=TeamCreateRequest,
    response=TeamMutationResponse,
    auth="required",
)
async def create_team(request: web.Request) -> web.Response:
    """Registers a team during REGISTRATION, or joins waitlist during NONE."""
    did, _ = _require_linked(request)
    sid = _resolve(request.match_info["season_id"])
    season = seasons.get_season(sid)
    if season is None:
        return _err("Season not found.", 404)

    try:
        body = await request.json()
    except Exception:
        return _err("Invalid JSON body.")
    if not isinstance(body, dict):
        return _err("Invalid JSON body.")

    team_name = str(body.get("team_name") or "").strip()
    raw_invited = body.get("invited_member_ids") or []
    if not isinstance(raw_invited, list):
        return _err("invited_member_ids must be a list.")
    invited = [str(x) for x in raw_invited]
    if not team_name:
        return _err("team_name is required.")

    if season.stage == TournamentStage.REGISTRATION:
        reg = Registration(sid)
        res = reg.register(team_name=team_name, captain_discord_id=did, invited_members=invited)
        if res is None:
            return _err("A team with that name already exists.")
        if not res:
            return _err("Could not register team (check links, team size, or existing team).")
        team = reg.get_team(team_name)
        send_event("team_created", season_id=sid, team_id=team_name)
        audit.log(_actor(request), "team_create", {"season_id": sid, "team_id": team_name})
        return web.json_response(
            TeamMutationResponse(
                ok=True,
                message="Team registered.",
                action="registered",
                team=team.to_public() if team else None,
            ).to_dict()
        )

    if season.stage == TournamentStage.NONE:
        ok, msg, entry = Waitlist(sid).add_strict(did, team_name, invited)
        if not ok:
            return _err(msg)
        audit.log(_actor(request), "waitlist_add", {"season_id": sid, "team_id": team_name})
        return web.json_response(
            TeamMutationResponse(
                ok=True,
                message=msg,
                action="waitlisted",
                entry=entry.to_dict() if entry else None,
            ).to_dict()
        )

    return _err("Registrations are closed for this season.")


@route(
    "POST",
    "/v1/seasons/{season_id}/teams/{team_id}/accept",
    response=TeamMutationResponse,
    auth="required",
)
async def accept_invite(request: web.Request) -> web.Response:
    """Accepts a pending team invitation."""
    did, _ = _require_linked(request)
    sid = _resolve(request.match_info["season_id"])
    team_id = request.match_info["team_id"]
    reg = Registration(sid)
    team = reg.team_of(did)
    if not team or team.id != team_id:
        return _err("You are not invited to this team.", 403)
    res = reg.accept(did)
    if res is None:
        return _err("This invitation has expired.")
    if not res:
        return _err("Could not accept invitation.")
    updated = reg.get_team(team_id)
    audit.log(_actor(request), "team_accept", {"season_id": sid, "team_id": team_id})
    return web.json_response(
        TeamMutationResponse(
            ok=True,
            message="Invitation accepted.",
            action="accepted",
            team=updated.to_public() if updated else None,
        ).to_dict()
    )


@route(
    "POST",
    "/v1/seasons/{season_id}/teams/{team_id}/decline",
    response=TeamMutationResponse,
    auth="required",
)
async def decline_invite(request: web.Request) -> web.Response:
    """Declines a pending team invitation."""
    did, _ = _require_linked(request)
    sid = _resolve(request.match_info["season_id"])
    team_id = request.match_info["team_id"]
    reg = Registration(sid)
    team = reg.team_of(did)
    if not team or team.id != team_id:
        return _err("You are not on this team.", 403)
    updated = reg.decline(did)
    if updated is None:
        return _err("Cannot decline (already registered or captain).")
    send_event("member_left", season_id=sid, team_id=team_id, discord_id=did)
    audit.log(_actor(request), "team_decline", {"season_id": sid, "team_id": team_id})
    return web.json_response(
        TeamMutationResponse(
            ok=True,
            message="Invitation declined.",
            action="declined",
            team=updated.to_public(),
        ).to_dict()
    )


@route(
    "POST",
    "/v1/seasons/{season_id}/teams/{team_id}/leave",
    response=TeamMutationResponse,
    auth="required",
)
async def leave_team(request: web.Request) -> web.Response:
    """Leaves a team before tournament start (transfers captaincy if captain)."""
    did, _ = _require_linked(request)
    sid = _resolve(request.match_info["season_id"])
    team_id = request.match_info["team_id"]
    reg = Registration(sid)
    team = reg.team_of(did)
    if not team or team.id != team_id:
        return _err("You are not on this team.", 403)
    ok, msg, updated, dissolved = reg.transfer_leave(did)
    if not ok:
        return _err(msg)
    if dissolved:
        send_event("team_dissolved", season_id=sid, team_id=team_id, role_id=updated.role_id if updated else 0, thread_id=updated.thread_id if updated else 0)
    else:
        send_event("member_left", season_id=sid, team_id=team_id, discord_id=did)
    audit.log(_actor(request), "team_leave", {"season_id": sid, "team_id": team_id})
    return web.json_response(
        TeamMutationResponse(
            ok=True,
            message=msg,
            action="dissolved" if dissolved else "left",
            team=None if dissolved or not updated else updated.to_public(),
        ).to_dict()
    )


@route(
    "POST",
    "/v1/seasons/{season_id}/teams/{team_id}/dissolve",
    response=TeamMutationResponse,
    auth="required",
)
async def dissolve_team(request: web.Request) -> web.Response:
    """Captain-only team dissolve before tournament start."""
    did, _ = _require_linked(request)
    sid = _resolve(request.match_info["season_id"])
    team_id = request.match_info["team_id"]
    ok, msg, old_team = Registration(sid).dissolve_team(team_id, did)
    if not ok:
        return _err(msg)
    send_event(
        "team_dissolved",
        season_id=sid,
        team_id=team_id,
        role_id=old_team.role_id if old_team else 0,
        thread_id=old_team.thread_id if old_team else 0,
    )
    audit.log(_actor(request), "team_dissolve", {"season_id": sid, "team_id": team_id})
    return web.json_response(
        TeamMutationResponse(ok=True, message=msg, action="dissolved").to_dict()
    )


@route(
    "POST",
    "/v1/seasons/{season_id}/teams/{team_id}/invite",
    body=TeamMemberRequest,
    response=TeamMutationResponse,
    auth="required",
)
async def invite_member(request: web.Request) -> web.Response:
    """Captain-only invite of a Discord user to the team."""
    did, _ = _require_linked(request)
    sid = _resolve(request.match_info["season_id"])
    team_id = request.match_info["team_id"]
    try:
        body = await request.json()
    except Exception:
        return _err("Invalid JSON body.")
    if not isinstance(body, dict):
        return _err("Invalid JSON body.")
    target = str(body.get("discord_id") or "").strip()
    if not target:
        return _err("discord_id is required.")
    ok, msg, updated = Registration(sid).invite_member(team_id, did, target)
    if not ok:
        return _err(msg)
    audit.log(_actor(request), "team_invite", {"season_id": sid, "team_id": team_id, "target": target})
    return web.json_response(
        TeamMutationResponse(
            ok=True,
            message=msg,
            action="invited",
            team=updated.to_public() if updated else None,
        ).to_dict()
    )


@route(
    "POST",
    "/v1/seasons/{season_id}/teams/{team_id}/kick",
    body=TeamMemberRequest,
    response=TeamMutationResponse,
    auth="required",
)
async def kick_member(request: web.Request) -> web.Response:
    """Captain-only kick of a team member before tournament start."""
    did, _ = _require_linked(request)
    sid = _resolve(request.match_info["season_id"])
    team_id = request.match_info["team_id"]
    try:
        body = await request.json()
    except Exception:
        return _err("Invalid JSON body.")
    if not isinstance(body, dict):
        return _err("Invalid JSON body.")
    target = str(body.get("discord_id") or "").strip()
    if not target:
        return _err("discord_id is required.")
    ok, msg, updated = Registration(sid).kick_member(team_id, did, target)
    if not ok:
        return _err(msg)
    send_event("member_kicked", season_id=sid, team_id=team_id, discord_id=target)
    audit.log(_actor(request), "team_kick", {"season_id": sid, "team_id": team_id, "target": target})
    return web.json_response(
        TeamMutationResponse(
            ok=True,
            message=msg,
            action="kicked",
            team=updated.to_public() if updated else None,
        ).to_dict()
    )


@route(
    "DELETE",
    "/v1/seasons/{season_id}/waitlist",
    response=TeamMutationResponse,
    auth="required",
)
async def leave_waitlist(request: web.Request) -> web.Response:
    """Removes the logged-in captain from the season waitlist."""
    did = _require_discord(request)
    sid = _resolve(request.match_info["season_id"])
    if not Waitlist(sid).remove(did):
        return _err("You are not on the waitlist as captain.", 404)
    audit.log(_actor(request), "waitlist_remove", {"season_id": sid})
    return web.json_response(
        TeamMutationResponse(ok=True, message="Removed from waitlist.", action="unwaitlisted").to_dict()
    )
