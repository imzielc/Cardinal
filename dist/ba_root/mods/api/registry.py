"""route registry: register handlers and attach them to the aiohttp app."""

from __future__ import annotations

from typing import Callable

REGISTRY: list[dict] = []


def route(method: str, path: str, **_meta):
    """register a handler for an HTTP method and path."""

    def decorator(func: Callable) -> Callable:
        REGISTRY.append({
            "method": method.upper(),
            "path": path,
            "handler": func,
        })
        return func

    return decorator


def attach(app) -> list[str]:
    """attach every registered handler. returns warnings for duplicate routes."""
    seen = set()
    warnings = []
    for entry in REGISTRY:
        key = (entry["method"], entry["path"])
        if key in seen:
            warnings.append(f"duplicate route: {entry['method']} {entry['path']}")
            continue
        seen.add(key)
        app.router.add_route(entry["method"], entry["path"], entry["handler"])
    return warnings
