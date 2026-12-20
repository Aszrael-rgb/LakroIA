"""Recordatorios: al vencer avisan al navegador y se anuncian por voz. Se guardan en disco
(brain/.recordatorios.json) y sobreviven a los reinicios del servidor."""
import asyncio
import json
import threading
from datetime import datetime, timedelta

import config

_loop = None
_notify = None  # coroutine function(message: str)
_file = config.BRAIN_DIR / ".recordatorios.json"
_pending: list[dict] = []
_lock = threading.Lock()


def _save() -> None:
    config.BRAIN_DIR.mkdir(parents=True, exist_ok=True)
    _file.write_text(json.dumps(_pending, ensure_ascii=False), encoding="utf-8")


def _schedule(when: datetime, message: str) -> None:
    delay = max(0.0, (when - datetime.now()).total_seconds())
    timer = threading.Timer(delay, _fire, args=(when.isoformat(), message))
    timer.daemon = True
    timer.start()


def init(loop: asyncio.AbstractEventLoop, notify) -> None:
    global _loop, _notify
    _loop, _notify = loop, notify
    try:
        saved = json.loads(_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        saved = []
    for r in saved:
        when = datetime.fromisoformat(r["when"])
        if when < datetime.now() - timedelta(hours=12):
            continue  # demasiado antiguo
        _pending.append(r)
        _schedule(when, r["message"])


def add(when: datetime, message: str) -> None:
    with _lock:
        _pending.append({"when": when.isoformat(), "message": message})
        _save()
    _schedule(when, message)


def _fire(when_iso: str, message: str) -> None:
    with _lock:
        _pending[:] = [r for r in _pending if not (r["when"] == when_iso and r["message"] == message)]
        _save()
    if _loop and _notify:
        asyncio.run_coroutine_threadsafe(_notify(message), _loop)
