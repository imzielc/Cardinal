"""jwt issuing and verifying, secret code comparison, admin gate."""

import secrets
import time

from server import config

JWT_ALG = "HS256"
JWT_TTL_SECONDS = 30 * 24 * 3600
REFRESH_THROTTLE_SECONDS = 60
LOGIN_WINDOW_SECONDS = 300
LOGIN_MAX_FAILURES = 5
LINK_THROTTLE_SECONDS = 30

_JWT = None
_refresh_last: dict[str, float] = {}
_login_failures: dict[str, list[float]] = {}
_link_last: dict[str, float] = {}


def login_retry_after(ip: str) -> float:
    """seconds remaining if ip exceeded failed secret-code attempts, else 0."""
    now = time.monotonic()
    cutoff = now - LOGIN_WINDOW_SECONDS
    recent = [t for t in _login_failures.get(ip, ()) if t > cutoff]
    if recent:
        _login_failures[ip] = recent
    else:
        _login_failures.pop(ip, None)
    if len(recent) >= LOGIN_MAX_FAILURES:
        return max(1.0, (recent[0] + LOGIN_WINDOW_SECONDS) - now)
    return 0.0


def note_login_failure(ip: str) -> None:
    now = time.monotonic()
    cutoff = now - LOGIN_WINDOW_SECONDS
    recent = [t for t in _login_failures.get(ip, ()) if t > cutoff]
    recent.append(now)
    _login_failures[ip] = recent


def clear_login_failures(ip: str) -> None:
    _login_failures.pop(ip, None)


def note_link_request(discord_id: str) -> float:
    """returns seconds left before the user may request another link code, else 0."""
    now = time.monotonic()
    last = _link_last.get(discord_id, 0.0)
    wait = (last + LINK_THROTTLE_SECONDS) - now
    if wait > 0:
        return wait
    _link_last[discord_id] = now
    return 0.0


def _load_jwt():
    """returns the pyjwt module, installing it via uv on first call if needed."""
    global _JWT
    if _JWT is not None:
        return _JWT
    try:
        import jwt
    except ImportError:
        import subprocess
        from server.storage import MODS_DIR

        subprocess.run(
            ["uv", "add", "pyjwt>=2.15.1"],
            check=True,
            cwd=str(MODS_DIR),
            stdout=subprocess.DEVNULL,
        )
        import jwt
    _JWT = jwt
    return _JWT


def verify_secret_code(input_code: str, stored: str) -> bool:
    """constant-time compare of the submitted code against the config value."""
    if not stored or not input_code:
        return False
    return secrets.compare_digest(input_code.encode("utf-8"), stored.encode("utf-8"))


def issue_jwt(
    sub: str,
    kind: str,
    *,
    is_admin: bool = False,
    discord_id: str | None = None,
    discord_name: str | None = None,
    discord_avatar: str | None = None,
) -> str:
    jwt = _load_jwt()
    now = int(time.time())
    return jwt.encode(
        {
            "sub": sub,
            "kind": kind,
            "is_admin": bool(is_admin),
            "discord_id": discord_id,
            "discord_name": discord_name,
            "discord_avatar": discord_avatar,
            "iat": now,
            "exp": now + JWT_TTL_SECONDS,
            "jti": secrets.token_hex(16),
        },
        config.api.jwt_secret,
        algorithm=JWT_ALG,
    )


def verify_jwt(token: str) -> dict | None:
    try:
        return _load_jwt().decode(token, config.api.jwt_secret, algorithms=[JWT_ALG])
    except Exception:
        return None


def is_master_token(token: str) -> bool:
    master = str(config.api.get("master_token") or "")
    if not master:
        return False
    return secrets.compare_digest(token.encode("utf-8"), master.encode("utf-8"))


def require_admin(request):
    """raises 401 if not authenticated, 403 if not admin. returns the auth dict."""
    from aiohttp import web

    auth = request.get("auth")
    if auth is None:
        raise web.HTTPUnauthorized(reason="Authentication required.")
    if not auth.get("is_admin"):
        raise web.HTTPForbidden(reason="Admin access required.")
    return auth


def note_refresh(discord_id: str) -> float:
    """records a refresh attempt. returns 0 if allowed, seconds-remaining if throttled."""
    now = time.monotonic()
    last = _refresh_last.get(discord_id, 0.0)
    elapsed = now - last
    if elapsed < REFRESH_THROTTLE_SECONDS:
        return REFRESH_THROTTLE_SECONDS - elapsed
    _refresh_last[discord_id] = now
    return 0.0