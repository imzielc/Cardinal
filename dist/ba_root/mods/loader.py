"""the mods loader."""

# ba_meta require api 9
import shutil
import os, sys
import subprocess
import threading
import time
from pathlib import Path
from traceback import format_exc

import babase
import bascenev1

RED = "\033[31m"
GREEN = "\033[32m"
RESET = "\033[0m"

AUTO_PULL_DELAY_SECONDS = 30
AUTO_PULL_TIMEOUT_SECONDS = 30

def _ensure_api() -> None:
    """spawns the api with `uv run` if it's not already up.

    the api restarts itself on crash; this only handles "never started".
    """
    import urllib.request
    from server import config
    from server.storage import MODS_DIR

    host = str(config.api.host)
    port = int(config.api.port)
    try:
        urllib.request.urlopen(
            f"http://{host}:{port}/v1/health", timeout=2
        ).close()
        return
    except Exception:
        pass

    uv = shutil.which("uv")
    if not uv:
        print("[api] uv not found, cannot spawn the api")
        return

    import importlib.util

    if importlib.util.find_spec("aiohttp") is None:
        subprocess.run([uv, "add", "aiohttp>=3.14.5"], cwd=str(MODS_DIR), check=True)

    env = os.environ.copy()
    env["PYTHONPATH"] = str(MODS_DIR)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    log_path = MODS_DIR / "api" / "api.log"
    with open(log_path, "a") as log:
        subprocess.Popen(
            [uv, "run", str(MODS_DIR / "api" / "main.py")],
            cwd=str(MODS_DIR),
            env=env,
            start_new_session=True,
            stdout=log,
            stderr=log,
        )
    print(f"[api] spawned the api in the background (logs: {log_path})")

def _pull_updates() -> None:
    """pulls the latest commits in the background. new code applies next restart.

    runs in a detached, low-priority child process so it can't interfere with
    gameplay. quiet unless something new was actually pulled or git failed.
    """
    time.sleep(AUTO_PULL_DELAY_SECONDS)

    try:
        from server import config
        if not config.read().get("auto_pull", True):
            return
    except Exception:
        return

    git = shutil.which("git")
    if not git:
        return

    repo_root = Path(__file__).resolve().parents[3]
    cmd = [git, "pull", "--ff-only"]
    nice = shutil.which("nice")
    if nice:
        cmd = [nice, "-n", "19"] + cmd

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(repo_root),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            out, err = proc.communicate(timeout=AUTO_PULL_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            print("[auto-pull] timed out")
            return
    except Exception as e:
        print(f"[auto-pull] {e}")
        return

    if proc.returncode != 0:
        msg = (err or out or "").strip()
        if msg:
            print(f"[auto-pull] failed: {msg}")
        return

    out = (out or "").strip()
    if out and "Already up" not in out:
        print(f"[auto-pull] pulled:\n{out}")

def _startup_tasks() -> None:
    """runs the api check and the auto-pull in order, off the game thread."""
    from server import config

    if config.api.enable:
        _ensure_api()
    if config.discord.enable:
        _ensure_bot()
    _pull_updates()


def _ensure_bot() -> None:
    """starts the bot if it isn't already running.

    the bot restarts itself on crash; this only handles "never started".
    """
    try:
        from discord_bot.launcher import ensure_bot

        ensure_bot()
    except Exception as e:
        print(f"[bot] failed to ensure bot: {e}")


_game_cmd_timer = None


def _start_game_command_watcher() -> None:
    """Polls durable game_commands off the logic thread and dispatches sync/cancel."""
    import functools

    from server.db import db

    def _apply(cmds: list[dict]) -> None:
        from tournament.manager import manager

        for item in cmds:
            cmd = item["command"]
            if cmd == "sync":
                manager.sync()
            elif cmd == "cancel":
                manager.cancel()

    def _poll_worker() -> None:
        try:
            cmds = db.pending_game_commands(limit=20)
            if not cmds:
                return
            for item in cmds:
                db.mark_game_command_processed(item["id"])
            babase.pushcall(functools.partial(_apply, cmds), from_other_thread=True)
        except Exception:
            pass

    def _tick() -> None:
        pool = getattr(babase.app, "threadpool", None)
        if pool is not None:
            pool.submit_no_wait(_poll_worker)
        else:
            threading.Thread(target=_poll_worker, daemon=True).start()

    global _game_cmd_timer
    try:
        with babase.ContextRef.empty():
            _game_cmd_timer = bascenev1.AppTimer(5.0, _tick, repeat=True)
    except Exception as exc:
        print(f"[db] game_commands watcher failed to start: {exc}")


# ba_meta export babase.Plugin
class Load(babase.Plugin):
    def __init__(self) -> None:
        try:
            self._load()
            print(f"{GREEN}Success: All the mods have been loaded.{RESET}")
        except:
            print(
                f"{RED}Error: The mods could not be loaded, contact the mod author.{RESET}"
            )
            print(f"The error is as following:\n {format_exc()}")

    def _load(self) -> None:
        # necessary imports
        import commands
        import patches
        import roles
        import server
        import tournament
        import stats
        import tiers
        import utilities

        # boot storages.
        server.config.bootstrap()
        roles.roles.bootstrap()
        roles.auth.bootstrap()
        tournament.seasons.bootstrap()
        stats.stats.bootstrap()
        tiers.tier_storage.bootstrap()
        from server.status import server_status_store

        server_status_store.start_heartbeat()

        # the tournament manager.
        if int(tournament.seasons.active_season) > 0:
            from tournament import manager
            manager.manager.initialize(season_id=tournament.seasons.active_season)

        # load commands.
        commands.load()

        # load utilities.
        utilities.load()

        # load patches.
        patches.load()

        # discord bot
        if server.config.discord.enable:
            from discord_bot import launcher

            launcher.setup(self=self)

        # reload hooks.
        bascenev1.reload_hooks()

        # start non-blocking game_commands watcher.
        _start_game_command_watcher()

        # spawn api and auto-pull in the background.
        threading.Thread(target=_startup_tasks, daemon=True).start()