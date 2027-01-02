"""Single queued graphics worker running inside the bot process.

Keeps Pillow rendering strictly off both the game thread and the Discord
event loop, survives game restarts, and avoids spawning concurrent uv run
subprocesses on a low-end VPS.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from typing import Any

from server.storage import MODS_DIR

GENERATOR_SCRIPT = MODS_DIR / "tournament" / "graphics" / "generator.py"


def _run_generator_sync(data: dict[str, Any]) -> int:
    uv = shutil.which("uv")
    if not uv:
        print("[render_worker] uv not found, skipping render")
        return 127
    env = os.environ.copy()
    env["PYTHONPATH"] = str(MODS_DIR)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [uv, "run", str(GENERATOR_SCRIPT), json.dumps(data)],
        env=env,
        check=False,
    )
    return proc.returncode


class RenderWorker:
    """Serializes graphics jobs through one bounded asyncio queue."""

    def __init__(self, maxsize: int = 32) -> None:
        self._queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=maxsize)
        self._task: asyncio.Task | None = None

    def start(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        if self._task is not None and not self._task.done():
            return
        target_loop = loop or asyncio.get_running_loop()
        self._task = target_loop.create_task(self._loop(), name="cardinal-render-worker")

    async def enqueue(self, data: dict[str, Any]) -> None:
        await self._queue.put(data)

    def enqueue_nowait(self, data: dict[str, Any]) -> bool:
        try:
            self._queue.put_nowait(data)
            return True
        except asyncio.QueueFull:
            print("[render_worker] queue full, dropping render job")
            return False

    async def _loop(self) -> None:
        while True:
            job = await self._queue.get()
            if job is None:
                self._queue.task_done()
                break
            try:
                rc = await asyncio.to_thread(_run_generator_sync, job)
                if rc != 0:
                    print(f"[render_worker] generator exited with code {rc}")
            except Exception as exc:
                print(f"[render_worker] render failed: {exc}")
            finally:
                self._queue.task_done()

    async def stop(self) -> None:
        if self._task is None:
            return
        await self._queue.put(None)
        try:
            await asyncio.wait_for(self._task, timeout=10.0)
        except asyncio.TimeoutError:
            self._task.cancel()
        self._task = None


render_worker = RenderWorker()
