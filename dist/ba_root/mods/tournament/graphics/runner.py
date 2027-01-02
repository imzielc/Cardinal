"""runs and generates the graphical images and queues them for the Discord bot"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading

from server.storage import MODS_DIR

GRAPHICS_DIR = MODS_DIR / "tournament" / "graphics"

_job_queue: queue.Queue[dict] = queue.Queue()
_worker_lock = threading.Lock()
_worker_started = False


def _worker() -> None:
    uv = shutil.which("uv")
    script_path = str(GRAPHICS_DIR / "generator.py")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(MODS_DIR)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    while True:
        data = _job_queue.get()
        try:
            if not uv:
                print("[graphics] uv not found, skipping render")
                continue
            subprocess.run([uv, "run", script_path, json.dumps(data)], env=env, check=False)
        except Exception as exc:
            print(f"[graphics] render failed: {exc}")
        finally:
            _job_queue.task_done()


def _ensure_worker() -> None:
    global _worker_started
    with _worker_lock:
        if _worker_started:
            return
        threading.Thread(target=_worker, daemon=True, name="cardinal-graphics").start()
        _worker_started = True


def run(data: dict) -> None:
    """queues a graphics render job (serialized off the game thread)."""
    _ensure_worker()
    _job_queue.put(data)
