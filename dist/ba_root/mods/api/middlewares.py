"""aiohttp middlewares: error, cors, auth, cache-control."""

from traceback import format_exc

from aiohttp import web

from server import config
from api.auth import is_master_token, verify_jwt
from api.revoked import revoked


def _normalize(payload: dict) -> dict:
    """secret and master sessions are always admin, even in older JWTs
    that predate the is_admin field."""
    if payload.get("kind") in ("secret", "master"):
        payload["is_admin"] = True
    return payload


def _authenticate(request: web.Request) -> dict | None:
    header = request.headers.get("Authorization", "")
    if header.startswith("Bearer "):
        token = header[7:].strip()
        if token and is_master_token(token):
            return {
                "kind": "master",
                "sub": "master",
                "jti": "",
                "is_admin": True,
                "discord_id": None,
                "discord_name": None,
            }
        if token:
            payload = verify_jwt(token)
            if payload and not revoked.is_revoked(payload.get("jti", "")):
                return _normalize(payload)
    cookie = request.cookies.get("admin_session")
    if cookie:
        payload = verify_jwt(cookie)
        if payload and not revoked.is_revoked(payload.get("jti", "")):
            return _normalize(payload)
    return None


@web.middleware
async def auth_middleware(request: web.Request, handler):
    request["auth"] = _authenticate(request)
    return await handler(request)


@web.middleware
async def cache_middleware(request: web.Request, handler):
    response = await handler(request)
    if (
        isinstance(response, web.Response)
        and response.status != 204
        and "gzip" in request.headers.get("Accept-Encoding", "")
    ):
        response.enable_compression()
    if (
        request.get("auth") is not None
        or request.path.startswith(("/v1/auth/", "/v1/me/", "/v1/admin/"))
    ):
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Pragma"] = "no-cache"
    elif "Cache-Control" not in response.headers:
        response.headers["Cache-Control"] = "public, max-age=30"
    return response


def _allowed_origin(request: web.Request) -> str:
    raw = str(config.api.get("frontend_url") or "*").strip()
    if raw == "*":
        return "*"
    allowed = [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]
    req_origin = (request.headers.get("Origin") or "").rstrip("/")
    if req_origin and req_origin in allowed:
        return req_origin
    return allowed[0] if allowed else "*"


@web.middleware
async def cors_middleware(request: web.Request, handler):
    if request.method == "OPTIONS":
        response = web.Response(status=204)
    else:
        try:
            response = await handler(request)
        except web.HTTPException as exc:
            response = exc
    response.headers["Access-Control-Allow-Origin"] = _allowed_origin(request)
    response.headers["Access-Control-Allow-Credentials"] = "true"
    response.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
    return response


@web.middleware
async def error_middleware(request: web.Request, handler):
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except Exception:
        print(f"[api] handler error: {format_exc()}")
        return web.json_response({"error": "internal_error"}, status=500)