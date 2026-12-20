"""Servidor FastAPI: sirve la interfaz y mantiene un WebSocket con el agente.

Protocolo (WebSocket /ws):
  Cliente -> servidor:  {"type":"text","text":"..."}   o   audio binario (webm del micrófono)
                        {"type":"confirm_reply","id":"...","ok":true|false}
  Servidor -> cliente:  {"type":"message","role":"user|assistant|system","text":"..."}
                        {"type":"tool","name":"..."}
                        {"type":"confirm","id":"...","text":"..."}
                        {"type":"speak","text":"...","audio": "<wav en base64> | null"}
                        {"type":"reminder","text":"..."}
                        {"type":"error","text":"..."}
                        {"type":"wake","command":"..."}   (se oyó "Lakro"; command puede ir vacío)
  Cliente -> servidor:  {"type":"wake","audio":"<wav 16 kHz en base64>"}  (clip de la escucha pasiva; "armed":true si es la orden tras activar)
"""
import asyncio
import base64
import json
import logging
import re
import time
import uuid
from datetime import datetime
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles

import brain
import config
import llm
import reflect
import reminders
import voice
import wake

log = logging.getLogger("agente")

clients: set[WebSocket] = set()
history: list[dict] = []
pending: dict[str, asyncio.Future] = {}
busy = asyncio.Lock()  # un turno del agente a la vez
reflecting = asyncio.Lock()  # una reflexión de memoria a la vez
last_activity = time.monotonic()
last_proactive = time.monotonic()
greeted = False
background: set[asyncio.Task] = set()


def touch() -> None:
    global last_activity
    last_activity = time.monotonic()


def spawn_bg(coro) -> None:
    t = asyncio.create_task(coro)
    background.add(t)
    t.add_done_callback(background.discard)


@asynccontextmanager
async def lifespan(_: FastAPI):
    brain.init()
    reminders.init(asyncio.get_running_loop(), on_reminder)
    spawn_bg(proactive_loop())
    spawn_bg(asyncio.to_thread(voice.warmup))  # Whisper listo antes de la primera frase
    yield


app = FastAPI(lifespan=lifespan)


async def broadcast(event: dict) -> None:
    for ws in list(clients):
        try:
            await ws.send_json(event)
        except Exception:
            clients.discard(ws)


def _plain(text: str) -> str:
    """Quita markdown básico para que la voz suene natural."""
    text = re.sub(r"[*_#`>]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _sentences(text: str) -> list[str]:
    """Trocea en frases para empezar a hablar antes de tener todo el audio."""
    parts = re.split(r"(?<=[.!?…])\s+", text)
    out: list[str] = []
    for p in parts:
        if out and len(out[-1]) < 30:
            out[-1] += " " + p
        else:
            out.append(p)
    return [p for p in out if p]


async def say(text: str) -> None:
    text = _plain(text)
    chunks = _sentences(text)
    for i, chunk in enumerate(chunks):
        try:
            audio = await asyncio.to_thread(voice.synthesize, chunk)
        except Exception as e:  # sin Piper o voz rota: la interfaz usa la voz del navegador
            log.warning("Piper falló: %s", e)
            audio = None
        payload = base64.b64encode(audio).decode() if audio else None
        await broadcast({"type": "speak", "text": chunk, "audio": payload, "last": i == len(chunks) - 1})


async def on_reminder(message: str) -> None:
    await broadcast({"type": "reminder", "text": message})
    await say(f"Recordatorio: {message}")


YES = {"si", "vale", "adelante", "hazlo", "dale", "ok", "okey", "confirmo", "procede", "claro", "venga", "correcto",
       "afirmativo", "acuerdo", "seguro", "autorizo", "autorizado", "perfecto", "exacto", "hecho", "bien", "yes"}
NO = {"no", "cancela", "cancelar", "cancelo", "para", "parar", "detente", "dejalo", "mejor", "nada", "negativo", "nunca", "olvidalo",
      "rechazo", "deniega", "denegar", "jamas", "tampoco"}


def confirm_answer(text: str) -> bool | None:
    """Interpreta una respuesta corta a una confirmación. None si no está claro."""
    words = re.findall(r"[a-zñ]+", brain.norm(text))
    if not words or len(words) > 7:
        return None
    if set(words) & NO:
        return False
    if set(words) & YES:
        return True
    return None


async def answer_pending(text: str) -> bool:
    """Si hay una confirmación esperando, esta frase es la respuesta. True si se ha consumido."""
    if not pending:
        return False
    ans = confirm_answer(text)
    if ans is None:
        await say("No te he entendido. ¿Sí o no?")
        await broadcast({"type": "rearm"})
        return True
    for fut in list(pending.values()):
        if not fut.done():
            fut.set_result(ans)
            break
    return True


async def confirm(text: str) -> bool:
    """Pregunta en la interfaz y espera el sí/no del usuario (máx. 60 s)."""
    cid = uuid.uuid4().hex
    fut = asyncio.get_running_loop().create_future()
    pending[cid] = fut
    await broadcast({"type": "confirm", "id": cid, "text": text})
    await say(text)
    try:
        return await asyncio.wait_for(fut, timeout=60)
    except asyncio.TimeoutError:
        return False
    finally:
        pending.pop(cid, None)
        await broadcast({"type": "confirm_done", "id": cid})


async def process(text: str) -> None:
    """Un turno completo. Nunca lanza: los errores se notifican a la interfaz."""
    if await answer_pending(text):
        return
    async with busy:
        try:
            prev = next((m["content"] for m in reversed(history) if m["role"] == "assistant"), "")
            await broadcast({"type": "message", "role": "user", "text": text})
            answer = await llm.respond(text, history, broadcast, confirm)
            await broadcast({"type": "message", "role": "assistant", "text": answer})
            touch()
            await say(answer)
        except Exception as e:
            log.exception("Error en el turno")
            return await fail(f"Error: {e}")
    spawn_bg(_reflect(text, prev))


async def _reflect(user_text: str, prev: str) -> None:
    async with reflecting:
        await reflect.reflect(user_text, prev, broadcast)


async def initiative(kind: str) -> None:
    """Lakro toma la palabra: saludo al conectar o comentario tras un rato de silencio."""
    global last_proactive
    async with busy:
        try:
            text = await llm.initiate(kind, history)
            if text:
                last_proactive = time.monotonic()
                touch()
                await broadcast({"type": "message", "role": "assistant", "text": text})
                await say(text)
        except Exception:
            log.exception("Error en la iniciativa")


async def proactive_loop() -> None:
    while True:
        await asyncio.sleep(30)
        mins = config.PROACTIVE_MINUTES
        hour = datetime.now().hour
        if not mins or not clients or busy.locked() or hour >= 23 or hour < 8:
            continue
        now = time.monotonic()
        if now - last_activity < mins * 60 or now - last_proactive < mins * 60:
            continue
        if brain.has_pending():
            await initiative("nudge")


async def process_audio(data: bytes) -> None:
    try:
        text = (await asyncio.to_thread(voice.transcribe, data)).strip()
    except Exception as e:
        log.exception("Error de transcripción")
        return await fail(f"No he podido transcribir el audio: {e}")
    if text:
        await process(text)
    else:
        await broadcast({"type": "message", "role": "system", "text": "No he entendido nada, ¿repites?"})
        await broadcast({"type": "idle"})


async def process_wake(b64: str, armed: bool = False) -> None:
    """Clip de la escucha pasiva. Sin armar: solo actúa si dice "Lakro". Armado (tras un aplauso doble
    o un "Lakro" suelto): el clip ES la orden, aunque no repita el nombre."""
    if busy.locked() and not (pending and armed):
        if armed:  # el agente aún está con otra cosa: no dejar la interfaz esperando
            await broadcast({"type": "message", "role": "system", "text": "Estoy con otra cosa, repítemelo en un momento."})
            await broadcast({"type": "idle"})
        return
    try:
        data = base64.b64decode(b64)
        text = (await asyncio.to_thread(voice.transcribe, data)).strip()
    except Exception:
        log.exception("Error en la comprobación de activación")
        if armed:
            await fail("No he podido transcribir el audio.")
        return
    touch()
    ok, rest = wake.check(text)
    log.info("clip %s %r -> wake=%s rest=%r", "armado" if armed else "pasivo", text, ok, rest)
    if pending and armed:
        await answer_pending(text)
        return
    if armed:
        command = rest if ok else text
        if command:
            await process(command)
        elif ok:  # solo ha repetido el nombre: sigue esperando la orden
            await broadcast({"type": "wake", "command": ""})
        else:
            await broadcast({"type": "message", "role": "system", "text": "No he entendido nada, ¿repites?"})
            await broadcast({"type": "idle"})
        return
    if ok:
        await broadcast({"type": "wake", "command": rest})
        if rest:
            await process(rest)


async def fail(text: str) -> None:
    await broadcast({"type": "error", "text": text})


@app.get("/api/info")
async def info() -> dict:
    return {"model": config.MODEL, "mode": llm.mode(), "whisper": config.WHISPER_DEVICE}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:
    global greeted
    await ws.accept()
    clients.add(ws)
    if not greeted:
        greeted = True
        spawn_bg(initiative("greet"))
    tasks: set[asyncio.Task] = set()

    def spawn(coro) -> None:
        # En segundo plano, para poder seguir recibiendo (p. ej. la respuesta a una confirmación)
        t = asyncio.create_task(coro)
        tasks.add(t)
        t.add_done_callback(tasks.discard)

    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            try:
                if msg.get("bytes"):
                    spawn(process_audio(msg["bytes"]))
                elif msg.get("text"):
                    data = json.loads(msg["text"])
                    kind = data.get("type")
                    if kind == "text" and str(data.get("text", "")).strip():
                        spawn(process(data["text"].strip()))
                    elif kind == "wake" and data.get("audio"):
                        spawn(process_wake(data["audio"], bool(data.get("armed"))))
                    elif kind == "confirm_reply":
                        fut = pending.get(data.get("id"))
                        if fut and not fut.done():
                            fut.set_result(bool(data.get("ok")))
            except Exception as e:  # un mensaje malo no debe cerrar el socket
                log.exception("Mensaje inválido")
                await fail(f"Mensaje no válido: {e}")
    except WebSocketDisconnect:
        pass
    finally:
        clients.discard(ws)
        for t in tasks:
            t.cancel()


# Debe ir al final para no tapar las rutas /ws y /api
app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="static")
