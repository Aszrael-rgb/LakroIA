"""Reflexión: tras cada intercambio, Lakro decide qué merece recordarse (como consolidar memoria).

Usa el mismo modelo de Ollama con una instrucción aparte y respuesta JSON. Solo se guardan hechos
que el usuario dijo explícitamente: cada recuerdo debe tener palabras que aparezcan en lo que dijo.
"""
import asyncio
import json
import logging
import re

import ollama

import brain
import config

log = logging.getLogger("agente")
client = ollama.Client(host=config.OLLAMA_HOST)

PROMPT = """Eres el módulo de memoria de un asistente personal. Lees el mensaje del usuario y extraes TODO lo que merezca recordarse a largo plazo sobre él.

Reglas:
- Si dudas, NO guardes nada: un recuerdo falso es peor que ninguno. Descarta lo confuso o que parezca un error de transcripción.
- Solo hechos que el USUARIO diga explícitamente en su mensaje. No inventes ni deduzcas.
- Un mensaje puede contener varios datos: devuelve una memoria por cada uno.
- Las órdenes al asistente (poner un recordatorio, buscar algo, abrir una app, decir la hora, mover un archivo) NO son recuerdos ni tareas del usuario: ignóralas.
- Si no hay nada importante (saludos, preguntas, órdenes, comentarios sobre el asistente o la conversación, opiniones sueltas), devuelve listas vacías.
- NUNCA conviertas una pregunta en un hecho: «cómo se llama mi hermana» no dice cómo se llama.
- Una tarea es algo que el usuario tiene que hacer o quiere hacer, no un dato ni una pregunta.
- Un dato del usuario es sobre él mismo, no sobre otra persona (la edad de su madre va en una nota de persona, no en «Edad»).
- tipo: "usuario" (datos del propio usuario), "persona" (alguien que menciona), "tarea" (algo que tiene que hacer o quiere hacer), "interes" (aficiones o gustos), "hecho" (otro dato o suceso importante).
- Para tipo "usuario" el título es el campo: Nombre, Edad, Ocupación, Ciudad, Cumpleaños...
- Para tipo "persona" el título es su nombre y el contenido, quién es y lo que cuenta de ella.
- contenido: una frase clara en tercera persona.
- importancia de 1 a 5.
- preguntas: hasta 2 preguntas de curiosidad natural y cercana que se podrían hacer más adelante sobre lo que contó.
- tareas_hechas: títulos de tareas que dice haber terminado.
- resumen: una frase breve solo si lo hablado fue relevante; si no, "".

Ejemplo 1
Mensaje: "Me llamo Lucía, tengo 34 años y trabajo de enfermera"
JSON: {"memorias":[{"tipo":"usuario","titulo":"Nombre","contenido":"Se llama Lucía","importancia":5},{"tipo":"usuario","titulo":"Edad","contenido":"Tiene 34 años","importancia":4},{"tipo":"usuario","titulo":"Ocupación","contenido":"Trabaja de enfermera","importancia":4}],"preguntas":["¿Qué tal son los turnos de enfermera?"],"tareas_hechas":[],"resumen":"Se presentó: Lucía, 34 años, enfermera."}

Ejemplo 2
Mensaje: "Mi madre Rosa cumple años el sábado y tengo que comprarle un regalo"
JSON: {"memorias":[{"tipo":"persona","titulo":"Rosa","contenido":"Es su madre y cumple años el sábado","importancia":4},{"tipo":"tarea","titulo":"Regalo para Rosa","contenido":"Tiene que comprar un regalo para el cumpleaños de su madre el sábado","importancia":4}],"preguntas":["¿Qué le vas a regalar a tu madre?"],"tareas_hechas":[],"resumen":""}

Ejemplo 3
Mensaje: "Ponme un recordatorio en diez minutos para llamar a Marta"
JSON: {"memorias":[],"preguntas":[],"tareas_hechas":[],"resumen":""}

Ejemplo 4
Mensaje: "Dime cómo se llama mi hermana y qué sabes de mí"
JSON: {"memorias":[],"preguntas":[],"tareas_hechas":[],"resumen":""}

Ejemplo 5
Mensaje: "Eso no tiene sentido, no entiendes nada"
JSON: {"memorias":[],"preguntas":[],"tareas_hechas":[],"resumen":""}

Responde SOLO con el JSON."""


_ASK = re.compile(
    r"^\s*(¿|que\b|qué\b|como\b|cómo\b|cual\b|cuál\b|cuales\b|cuándo\b|cuando\b|donde\b|dónde\b|quien\b|quién\b|cuanto\b|cuánto\b|por que\b|por qué\b|"
    r"dime|di me|cuentame|cuéntame|dame|abre|abrir|busca|pon\b|ponme|crea|borra|mueve|cierra|lista|muestra|ensename|enséñame|explica|ayudame|ayúdame|oye|a ver)",
    re.I,
)


def declarative(text: str) -> str:
    """Se queda solo con las frases afirmativas: de una pregunta o una orden no se aprende ningún hecho."""
    parts = re.split(r"(?<=[.!?…])\s+|\n+", text)
    keep = [p for p in parts if p.strip() and "?" not in p and "¿" not in p and not _ASK.match(p)]
    return " ".join(keep).strip()


def _entities_ok(mem: dict, said: str, kind: str = "hecho") -> bool:
    """Los nombres propios y números del recuerdo deben aparecer en lo que dijo el usuario."""
    said_n = brain.norm(said)
    content = re.findall(r"[\wÁÉÍÓÚÑáéíóúñ]+", str(mem.get("contenido", "")))
    # El título es el nombre del campo («Edad»), salvo en personas, donde es el nombre de alguien
    words = (re.findall(r"[\wÁÉÍÓÚÑáéíóúñ]+", str(mem.get("titulo", ""))) if kind == "persona" else []) + content[1:]
    for w in words:
        if (w[0].isupper() and len(w) > 2) or w.isdigit():
            if brain.norm(w) not in said_n:
                return False
    return any(w.isdigit() and brain.norm(w) in said_n for w in content) if brain.norm(str(mem.get("titulo", ""))) == "edad" else True


def _grounded(mem: dict, user_text: str) -> bool:
    """El recuerdo debe apoyarse en algo que el usuario dijo (evita que el modelo se invente cosas)."""
    said = set(brain.tokens(user_text)) | set(brain.norm(user_text).split())
    words = brain.tokens(f"{mem.get('titulo', '')} {mem.get('contenido', '')}")
    return any(w in said for w in words)


def _chat(user_text: str, prev: str = "") -> dict:
    # El mensaje anterior del asistente solo ayuda con respuestas muy cortas («29»); en las demás se cuela como si fuera un dato
    prev = prev if len(user_text.split()) <= 4 else ""
    ctx = f'(Contexto, solo para entender respuestas cortas: el asistente acababa de decir «{prev[:200]}»)\n' if prev else ""
    msg = f'{ctx}Mensaje: "{user_text}"\nJSON:'
    resp = client.chat(
        model=config.MODEL,
        messages=[{"role": "system", "content": PROMPT}, {"role": "user", "content": msg}],
        format="json",
        options={"temperature": 0.0, "num_ctx": config.LLM_CTX},
    )
    data = json.loads(resp.message.content or "{}")
    return data if isinstance(data, dict) else {}


def _apply(data: dict, user_text: str) -> list[str]:
    saved = []
    for m in data.get("memorias") or []:
        if not isinstance(m, dict) or not m.get("titulo") or not m.get("contenido"):
            continue
        kind = brain.norm(str(m.get("tipo", "hecho"))).strip()
        why = None if _grounded(m, user_text) and _entities_ok(m, user_text, kind) else "no está en lo que dijo el usuario"
        why = why or brain.invalid_reason(kind, str(m["titulo"]), str(m["contenido"]))
        if why:
            log.info("memoria descartada (%s): %s", why, m)
            continue
        if len(saved) >= 4:
            break
        res = brain.remember(kind, str(m["titulo"]), str(m["contenido"]), m.get("importancia", 3))
        if res:
            saved.append(res)
    for done in data.get("tareas_hechas") or []:
        t = brain.task_done(str(done))
        if t:
            saved.append(f"tarea hecha: {t}")
    # Curiosidad solo si el usuario contó algo personal (personas, tareas, gustos), no por datos sueltos
    personal = any(isinstance(m, dict) and brain.norm(str(m.get("tipo"))) in ("persona", "tarea", "interes", "hecho") for m in data.get("memorias") or [])
    mem_words = set()
    for m in data.get("memorias") or []:
        if isinstance(m, dict):
            mem_words |= set(brain.tokens(f"{m.get('titulo', '')} {m.get('contenido', '')}"))
    for q in (data.get("preguntas") or [])[:2] if personal else []:
        # la pregunta debe hablar de lo que contó (si no, suele ser una tontería) y ser corta
        if isinstance(q, str) and len(q) <= 120 and mem_words & set(brain.tokens(q)):
            brain.add_question(q)
    brain.log_diary(str(data.get("resumen") or ""))
    return saved


async def reflect(user_text: str, prev: str, emit) -> None:
    """Lanza la reflexión sin bloquear la respuesta. Nunca lanza excepciones."""
    said = declarative(user_text)
    if len(said.split()) < 3:
        return  # solo preguntas, órdenes o frases sueltas: no hay nada que recordar
    try:
        data = await asyncio.to_thread(_chat, said, prev)
        saved = await asyncio.to_thread(_apply, data, said)
        for s in saved:
            await emit({"type": "memory", "text": s})
    except Exception:
        log.exception("Error en la reflexión")
