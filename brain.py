"""Cerebro de Lakro: memoria a largo plazo como un vault de notas Markdown.

La carpeta `brain/` se puede abrir con Obsidian ("Abrir carpeta como vault") y editar a mano:
Lakro relee los cambios. Estructura:

  brain/usuario/    datos del usuario (Nombre, Edad, Ocupación...)      una nota por dato
  brain/personas/   gente que el usuario menciona                        una nota por persona
  brain/tareas/     cosas pendientes (estado: pendiente | hecha)
  brain/intereses/  aficiones y temas que le gustan al usuario
  brain/hechos/     otros datos o sucesos importantes
  brain/diario/     un archivo por día con un resumen de lo hablado (memoria episódica)
  brain/curiosidad.md   preguntas que Lakro quiere hacer (lista de tareas de Obsidian)

Como en una memoria real: lo que se menciona más y es más importante pesa más al recordar,
lo reciente pesa más, y las notas se enlazan entre sí con [[wikilinks]].
"""
import json
import re
import shutil
import threading
import unicodedata
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path

import config

DIR = Path(config.BRAIN_DIR)
FOLDERS = {
    "usuario": "usuario",
    "persona": "personas",
    "tarea": "tareas",
    "interes": "intereses",
    "hecho": "hechos",
}
# Datos de uso único: un valor nuevo sustituye al anterior (la edad cambia, el nombre no se acumula).
SINGLE = {"nombre", "edad", "ocupacion", "ciudad", "cumpleanos", "trabajo", "estudios", "pais"}
# Lo básico que Lakro quiere saber del usuario, con la pregunta natural para cada hueco.
GAPS = [
    ("nombre", "¿Cómo te llamas, por cierto? Llevo un rato hablando contigo sin saberlo."),
    ("edad", "Oye, ¿cuántos años tienes? Por curiosidad, no por el carnet."),
    ("ocupacion", "¿A qué te dedicas? ¿Trabajas, estudias, o ambas cosas a la vez?"),
    ("ciudad", "¿De dónde eres? Me da por imaginarme el sitio."),
    ("personas", "¿Quién es la gente importante en tu vida? Me gusta saber con quién trata uno."),
    ("aficiones", "¿Qué te gusta hacer cuando no estás delante del ordenador?"),
]
DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
         "septiembre", "octubre", "noviembre", "diciembre"]
STOPWORDS = set(
    "el la los las un una unos unas de del al y o u e a en con por para que como mas pero si no es son "
    "fue era soy eres me te se lo le les mi tu su sus mis tus nos ya muy esto eso esta este ese esa hay "
    "he has ha han ser estar tengo tiene tienes quiero puedes puedo hoy ayer".split()
)

_lock = threading.RLock()
_notes: dict[str, dict] = {}      # slug -> nota
_mtimes: dict[str, float] = {}
_questions: list[dict] = []
_state: dict = {}
_candidate: str | None = None     # pregunta que se ofreció al modelo en el último contexto


# ---------------------------------------------------------------- utilidades
def norm(text: str) -> str:
    text = unicodedata.normalize("NFD", str(text).lower())
    return "".join(c for c in text if unicodedata.category(c) != "Mn")


def slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", norm(title)).strip()


def tokens(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9]+", norm(text)):
        if w in STOPWORDS or (len(w) < 3 and not w.isdigit()):
            continue
        out.append(w[:5] if len(w) > 5 else w)  # "estudiando"/"estudio" -> "estud"
    return out


def now_es(dt: datetime | None = None) -> str:
    dt = dt or datetime.now()
    parte = "madrugada" if dt.hour < 6 else "mañana" if dt.hour < 13 else "tarde" if dt.hour < 21 else "noche"
    return f"{DIAS[dt.weekday()]} {dt.day} de {MESES[dt.month - 1]} de {dt.year}, {dt:%H:%M} ({parte})"


def _clean_name(title: str) -> str:
    return re.sub(r'[\\/:*?"<>|#^\[\]]', "", title).strip()[:80] or "Sin título"


# ---------------------------------------------------------------- persistencia
def _parse(path: Path) -> dict | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    meta, body = {}, raw
    m = re.match(r"^---\n(.*?)\n---\n?(.*)$", raw, re.S)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
        body = m.group(2)
    title = path.stem
    body = re.sub(r"^#\s+.*\n+", "", body.lstrip("\n"), count=1)
    kind = next((k for k, f in FOLDERS.items() if f == path.parent.name), meta.get("tipo", "hecho"))
    return {"path": path, "kind": kind, "title": title, "meta": meta, "body": body.strip()}


def _write(n: dict) -> None:
    meta = {"tipo": n["kind"], **n["meta"]}
    head = "\n".join(f"{k}: {v}" for k, v in meta.items())
    n["path"].parent.mkdir(parents=True, exist_ok=True)
    n["path"].write_text(f"---\n{head}\n---\n# {n['title']}\n\n{n['body']}\n", encoding="utf-8")
    _mtimes[str(n["path"])] = n["path"].stat().st_mtime


def _scan(force: bool = False) -> None:
    """Relee el vault si algo cambió en disco (por ejemplo, editado desde Obsidian)."""
    with _lock:
        files = {}
        for folder in FOLDERS.values():
            d = DIR / folder
            if d.exists():
                for p in d.glob("*.md"):
                    files[str(p)] = p.stat().st_mtime
        if not force and files == {k: v for k, v in _mtimes.items() if k in files} and len(files) == len(_notes):
            return
        _notes.clear()
        _mtimes.clear()
        for path, mt in files.items():
            n = _parse(Path(path))
            if n:
                _notes[slug(n["title"])] = n
                _mtimes[path] = mt


def _load_state() -> None:
    global _questions, _state
    f = DIR / ".estado.json"
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        _state = data.get("state", {})
        _questions = data.get("questions", [])
    except (OSError, json.JSONDecodeError):
        _state, _questions = {}, []


def _save_state() -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    (DIR / ".estado.json").write_text(
        json.dumps({"state": _state, "questions": _questions}, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    # Vista legible/editable de las curiosidades pendientes
    lines = ["# Curiosidad", "", "Cosas que Lakro quiere preguntarte. Marca con [x] las que ya no hagan falta.", ""]
    for q in _questions:
        lines.append(f"- [{'x' if q.get('done') else ' '}] {q['q']}")
    (DIR / "curiosidad.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def init() -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    for f in FOLDERS.values():
        (DIR / f).mkdir(exist_ok=True)
    (DIR / "diario").mkdir(exist_ok=True)
    _load_state()
    _scan(force=True)
    readme = DIR / "LEEME.md"
    if not readme.exists():
        readme.write_text(
            "# Cerebro de Lakro\n\nAbre esta carpeta como vault en Obsidian para ver y editar lo que Lakro recuerda. "
            "Cada nota es un recuerdo; los [[enlaces]] conectan personas, tareas y datos. "
            "Si borras o corriges una nota, Lakro lo asume en la siguiente conversación.\n",
            encoding="utf-8",
        )


# ---------------------------------------------------------------- validación de recuerdos
# Un recuerdo malo es peor que ninguno: Lakro lo repetiría con total seguridad. Estas reglas
# rechazan lo que no es un hecho claro y dicho por el usuario (las usan reflect.py y audit()).
_FAMILY = re.compile(r"\b(madre|padre|mama|papa|herman[oa]s?|abuel[oa]s?|novi[oa]|espos[oa]|pareja|amig[oa]s?|jefe|jefa|primo|prima|tio|tia|hij[oa]s?|compan[ez]ero|companera|profesor[a]?)\b")
_META = re.compile(
    r"\b(asistente|lakro|lacro|mis palabras|mi nombre|mis )\b|el usuario ha mencionado|es una persona que|es algo que le|le ha dicho|no entiende|"
    r"\bpregunta|pregunto|quiere saber|se pregunta|opina|comentario|\bpuede que\b|podria|quizas|tal vez|parece que|no sabe quien|necesita (spotify|abrir|que)"
)
_BAD_TITLES = {"comentario", "usuario", "interes", "estilo de comunicacion", "responsabilidades", "personalidad", "opinion",
               "pregunta", "consulta", "conversacion", "nota", "dato", "informacion", "otro", "otros"}
_TASK = re.compile(r"tiene que|debe\b|quiere (hacer|comprar|ir|terminar|entregar|llamar|aprender|probar|ver)|va a\b|necesita|hay que|pendiente|"
                   r"entregar|comprar|llamar|examen|cita\b|reunion|recordar|acabar|terminar|preparar|apuntar")
_NOT_TASK = re.compile(r"saber|opina|pregunta|se llama|es lo mismo|nombre del|nombre de la|integrantes|quien es|que es\b")


def invalid_reason(kind: str, title: str, content: str) -> str | None:
    """Motivo por el que NO debe guardarse este recuerdo, o None si vale."""
    t, c = norm(title), norm(content)
    if len(t) < 2 or len(t) > 40 or t in _BAD_TITLES:
        return "título vacío o genérico"
    if len(c.split()) < 2 or len(c) > 220:
        return "contenido demasiado corto o largo"
    if "?" in content or "¿" in content:
        return "es una pregunta"
    if _META.search(c):
        return "habla de la conversación, no de un hecho"
    if kind == "usuario" and _FAMILY.search(c):
        return "habla de otra persona, no del usuario"
    if kind == "usuario" and t == "edad" and not re.search(r"\d", c):
        return "edad sin número"
    if kind == "tarea" and (not _TASK.search(c) or _NOT_TASK.search(c)):
        return "no es una tarea pendiente"
    if kind == "persona" and len(c.split()) < 3:
        return "no dice nada de la persona"
    return None


def audit(apply: bool = False) -> list[tuple[str, str]]:
    """Revisa todo el vault con las reglas de arriba. Con apply=True, quita las frases malas y manda a
    la papelera las notas que se quedan vacías. Devuelve [(nota, motivo)]."""
    out = []
    with _lock:
        _scan(force=True)
        for key, n in list(_notes.items()):
            bullets = _bullets(n["body"])
            keep = []
            for b in bullets:
                why = invalid_reason(n["kind"], n["title"], b)
                if why:
                    out.append((f"{n['kind']}/{n['title']}: {b[:70]}", why))
                else:
                    keep.append(b)
            if len(keep) == len(bullets):
                continue
            if not apply:
                continue
            if not keep:
                trash = DIR / ".papelera"
                trash.mkdir(exist_ok=True)
                shutil.move(str(n["path"]), str(trash / n["path"].name))
                _notes.pop(key, None)
            else:
                rel = re.search(r"^Relacionado:.*$", n["body"], re.M)
                n["body"] = "\n".join(f"- {b}" for b in keep) + (f"\n\n{rel.group(0)}" if rel else "")
                _write(n)
        if apply:
            _scan(force=True)
            before = len(_questions)
            _questions[:] = [x for x in _questions if len(x["q"]) <= 100 and not _BAD_Q.search(x["q"].lower())]
            if len(_questions) != before:
                out.append((f"{before - len(_questions)} preguntas de curiosidad", "absurdas o demasiado vagas"))
            _save_state()
    return out


def hotwords() -> str:
    """Nombres propios que Whisper debe esperar oír: el agente, el usuario y la gente que conoce."""
    with _lock:
        _scan()
        names = ["Lakro"]
        for n in _notes.values():
            if n["kind"] == "persona":
                names.append(n["title"])
            elif n["kind"] == "usuario" and slug(n["title"]) == "nombre":
                m = re.search(r"(?:llama|es)\s+([A-ZÁÉÍÓÚÑ][\wáéíóúñ]+)", " ".join(_bullets(n["body"])))
                if m:
                    names.append(m.group(1))
        return ", ".join(dict.fromkeys(names))[:200]


# ---------------------------------------------------------------- escribir recuerdos
def _links_for(text: str, own: str) -> list[str]:
    ntext = " " + norm(text) + " "
    out = []
    for s, n in _notes.items():
        if s != own and len(s) >= 3 and f" {s} " in ntext and n["kind"] != "usuario":
            out.append(n["title"])
    return out


def _bullets(body: str) -> list[str]:
    return [l[2:].strip() for l in body.splitlines() if l.startswith("- ")]


def remember(kind: str, title: str, content: str, importance: int = 3) -> str:
    """Crea o refuerza un recuerdo. Devuelve una descripción corta de lo que ha hecho."""
    kind = kind if kind in FOLDERS else "hecho"
    title, content = _clean_name(title), content.strip().rstrip(".")
    if not content:
        return ""
    importance = max(1, min(5, int(importance or 3)))
    with _lock:
        _scan()
        key = slug(title)
        today = date.today().isoformat()
        n = _notes.get(key)
        if n is None:
            n = {
                "path": DIR / FOLDERS[kind] / f"{title}.md", "kind": kind, "title": title, "body": "",
                "meta": {"importancia": importance, "creado": today, "actualizado": today, "menciones": 0},
            }
            if kind == "tarea":
                n["meta"]["estado"] = "pendiente"
            _notes[key] = n
            action = "nuevo"
        else:
            action = "reforzado"
        bullets = _bullets(n["body"])
        if kind == "usuario" and key in SINGLE:
            if bullets and norm(bullets[-1]) != norm(content):
                action = "actualizado"
            bullets = [content]
        elif not any(SequenceMatcher(None, norm(b), norm(content)).ratio() > 0.85 or norm(content) in norm(b) for b in bullets):
            bullets.append(content)
        else:
            action = "reforzado"
        links = _links_for(content + " " + title, key)
        old = re.search(r"^Relacionado:(.*)$", n["body"], re.M)
        if old:
            links += re.findall(r"\[\[(.*?)\]\]", old.group(1))
        links = list(dict.fromkeys(links))
        body = "\n".join(f"- {b}" for b in bullets)
        if links:
            body += "\n\nRelacionado: " + " ".join(f"[[{l}]]" for l in links)
        n["body"] = body
        n["meta"]["menciones"] = int(n["meta"].get("menciones", 0)) + 1
        n["meta"]["actualizado"] = today
        n["meta"]["importancia"] = max(importance, int(n["meta"].get("importancia", 3)))
        _write(n)
        close_gap(title)
        return f"{action}: {title} → {content}"


def forget(title: str) -> str:
    with _lock:
        _scan()
        n = _notes.pop(slug(title), None)
        if not n:
            best = max(_notes.values(), key=lambda x: SequenceMatcher(None, slug(x["title"]), slug(title)).ratio(), default=None)
            if best and SequenceMatcher(None, slug(best["title"]), slug(title)).ratio() > 0.75:
                n = _notes.pop(slug(best["title"]))
        if not n:
            return f"No tengo ningún recuerdo llamado «{title}»."
        trash = DIR / ".papelera"
        trash.mkdir(exist_ok=True)
        shutil.move(str(n["path"]), str(trash / n["path"].name))
        _mtimes.pop(str(n["path"]), None)
        return f"Olvidado: {n['title']} (queda en la papelera del vault)."


def task_done(title: str) -> str:
    with _lock:
        _scan()
        tasks = [n for n in _notes.values() if n["kind"] == "tarea" and n["meta"].get("estado") != "hecha"]
        n = max(tasks, key=lambda x: SequenceMatcher(None, slug(x["title"]), slug(title)).ratio(), default=None)
        if not n or SequenceMatcher(None, slug(n["title"]), slug(title)).ratio() < 0.5:
            return ""
        n["meta"]["estado"] = "hecha"
        n["meta"]["actualizado"] = date.today().isoformat()
        _write(n)
        return n["title"]


def log_diary(summary: str) -> None:
    summary = summary.strip()
    if not summary:
        return
    f = DIR / "diario" / f"{date.today().isoformat()}.md"
    with _lock:
        if not f.exists():
            f.write_text(f"# {now_es().split(',')[0]}\n\n", encoding="utf-8")
        with f.open("a", encoding="utf-8") as fh:
            fh.write(f"- {datetime.now():%H:%M} {summary}\n")


# ---------------------------------------------------------------- recordar
def search(query: str, k: int = 5, toks: list[str] | None = None, kinds: set[str] | None = None) -> list[dict]:
    with _lock:
        _scan()
        q = toks if toks is not None else tokens(query)
        if not q:
            return []
        scored = []
        today = date.today()
        for n in _notes.values():
            if kinds and n["kind"] not in kinds:
                continue
            ttoks, btoks = tokens(n["title"]), tokens(n["body"])
            s = sum(3 * ttoks.count(t) + btoks.count(t) for t in q)
            if not s:
                continue
            imp = int(n["meta"].get("importancia", 3))
            ment = int(n["meta"].get("menciones", 1))
            try:
                age = (today - date.fromisoformat(n["meta"].get("actualizado", today.isoformat()))).days
            except ValueError:
                age = 0
            s *= (1 + 0.15 * imp) * (1 + 0.05 * min(ment, 10)) * (1 / (1 + age / 60))
            scored.append((s, n))
        scored.sort(key=lambda x: -x[0])
        return [n for _, n in scored[:k]]


def _line(n: dict) -> str:
    b = " ".join(_bullets(n["body"])) or n["body"].replace("\n", " ")
    b = re.sub(r"\s*Relacionado:.*$", "", b)
    return f"{n['title']}: {b}"[:220]


# Palabras de la pregunta que no dicen QUÉ se busca («cómo se llama», «cuántos tengo»...)
_Q_DROP = {"llama", "llamas", "llaman", "llamo", "cuant", "cuanta", "cuanto", "como", "cual", "cuale", "quien", "donde", "cuand", "dime", "tengo",
           "todo", "sepas", "sabes", "sobre", "cuent", "recue", "acuer"}
_SYN = {"anos": ["edad"], "edad": ["anos"], "nombr": ["llama"], "vivo": ["ubica", "ciuda", "vive"], "dedic": ["ocupa", "traba"],
        "estud": ["estud"], "cumpl": ["cumpl"], "traba": ["ocupa", "traba"], "origen": ["origen"]}
_FIRST = re.compile(r"\b(mi|mis|me|tengo|soy|yo|vivo|llamo|dedico|estudio|trabajo)\b")
_REL = re.compile(r"\b(hermana|hermano|madre|padre|mama|papa|abuel[oa]|novi[oa]|pareja|amig[oa]|jefe|jefa|primo|prima|tio|tia|hij[oa]|companer[oa])\b")


def recall_text(query: str) -> str:
    q = norm(query)
    toks = [t for t in tokens(query) if t not in _Q_DROP]
    toks += [x for t in list(toks) for x in _SYN.get(t, [])]
    rel = bool(_REL.search(q))
    # Quien pregunta por sí mismo («mi nombre», «cuántos años tengo») no debe recibir datos de otras personas,
    # y quien pregunta por un familiar («mi hermana») solo debe recibir notas de personas.
    kinds = {"persona"} if rel else ({"usuario", "hecho", "interes", "tarea"} if _FIRST.search(q) else None)
    found = search(query, 6, toks=toks, kinds=kinds) if toks else []
    if found:
        return "\n".join(f"- ({n['kind']}) {_line(n)}" for n in found)
    generic = not [t for t in toks if t not in {"mi", "mis", "yo", "usuario", "persona"}]
    if not generic:  # preguntaba por algo concreto y no hay nada: no se rellena con otros datos
        return "No tengo nada guardado sobre eso."
    # Consulta general ("¿qué sabes de mí?"): resumen de lo más importante
    with _lock:
        _scan()
        allnotes = sorted(_notes.values(), key=lambda n: -int(n["meta"].get("importancia", 3)))[:12]
    return "\n".join(f"- ({n['kind']}) {_line(n)}" for n in allnotes) or "Todavía no sé nada de esto."


def known_fields() -> set[str]:
    with _lock:
        _scan()
        out = {slug(n["title"]) for n in _notes.values() if n["kind"] == "usuario"}
        synonyms = {"ciudad": {"origen", "ubicacion", "pais", "residencia", "procedencia"},
                    "ocupacion": {"estudios", "trabajo", "profesion", "empleo", "desarrollo"},
                    "aficiones": {"ocio", "intereses", "hobbies", "gustos"}}
        for field, alts in synonyms.items():
            if out & alts:
                out.add(field)
        if any(n["kind"] == "persona" for n in _notes.values()):
            out.add("personas")
        if any(n["kind"] == "interes" for n in _notes.values()) or "aficiones" in out:
            out.add("aficiones")
        return out


def profile_brief() -> str:
    with _lock:
        _scan()
        return "; ".join(_line(n) for n in _notes.values() if n["kind"] == "usuario") or "(nada todavía)"


# ---------------------------------------------------------------- curiosidad
_BAD_Q = re.compile(r"tipo de|qu[eé] es\b|qu[eé] significa|por qu[eé] necesita|qu[eé] hacen|qu[eé] relaci[oó]n|qu[eé] opina|a qu[eé] hora")


def add_question(q: str) -> None:
    q = q.strip()
    if len(q) < 8 or len(q) > 100 or _BAD_Q.search(q.lower()):
        return
    with _lock:
        if any(SequenceMatcher(None, norm(x["q"]), norm(q)).ratio() > 0.8 for x in _questions):
            return
        _questions.append({"q": q, "added": date.today().isoformat(), "asked": 0, "done": False})
        del _questions[:-30]
        _save_state()


def close_gap(title: str) -> None:
    """Si se ha aprendido algo, las preguntas sobre ello dejan de hacer falta."""
    key = slug(title)
    for field, question in GAPS:
        if key == field:
            for x in _questions:
                if x["q"] == question:
                    x["done"] = True


def _question_pool() -> list[tuple[str, str | None]]:
    known = known_fields()
    pool = [(q, None) for field, q in GAPS if field not in known]
    pool = [p for p in pool if not any(x["q"] == p[0] and (x["done"] or x["asked"] >= 2) for x in _questions)]
    pool += [(x["q"], x["q"]) for x in _questions if not x["done"] and x["asked"] < 2]
    return pool


def _question_allowed() -> bool:
    return _state.get("turns_since_q", 99) >= 4


def next_question() -> str | None:
    with _lock:
        pool = _question_pool()
        # Primero lo que el usuario ha contado (más relevante), luego los huecos básicos
        pool.sort(key=lambda p: 0 if p[1] else 1)
        return pool[0][0] if pool else None


def mark_asked(question: str) -> None:
    with _lock:
        for x in _questions:
            if x["q"] == question:
                x["asked"] += 1
        if not any(x["q"] == question for x in _questions):
            _questions.append({"q": question, "added": date.today().isoformat(), "asked": 1, "done": False})
        _state["turns_since_q"] = 0
        _save_state()


def has_pending() -> bool:
    return bool(_question_pool()) or bool(pending_tasks())


def pending_tasks() -> list[dict]:
    with _lock:
        _scan()
        return [n for n in _notes.values() if n["kind"] == "tarea" and n["meta"].get("estado") != "hecha"]


# ---------------------------------------------------------------- contexto para el modelo
def context(user_text: str) -> str:
    """Bloque de texto con lo que Lakro recuerda y le conviene tener presente en este turno."""
    global _candidate
    with _lock:
        _scan()
        parts = []
        user = [n for n in _notes.values() if n["kind"] == "usuario"]
        if user:
            parts.append("Lo que sabes del usuario:\n" + "\n".join(f"- {_line(n)}" for n in user))
        else:
            parts.append("Todavía no sabes nada del usuario: ni su nombre.")
        people = [n["title"] for n in _notes.values() if n["kind"] == "persona"]
        if people:
            parts.append("Personas que conoces por él: " + ", ".join(people[:12]) + ".")
        tasks = pending_tasks()
        if tasks:
            parts.append("Tareas pendientes suyas: " + "; ".join(_line(n) for n in tasks[:6]) + ".")
        rel = [n for n in search(user_text, 4) if n["kind"] != "usuario"]
        if rel:
            parts.append("Recuerdos relacionados con lo que dice:\n" + "\n".join(f"- {_line(n)}" for n in rel))
        last = _state.get("last_seen")
        if last:
            try:
                delta = datetime.now() - datetime.fromisoformat(last)
                if delta > timedelta(hours=3):
                    h = int(delta.total_seconds() // 3600)
                    parts.append(f"La última vez que hablasteis fue hace {h // 24} días." if h >= 48 else f"La última vez que hablasteis fue hace {h} horas.")
            except ValueError:
                pass
        _candidate = None
        if _question_allowed():
            q = next_question()
            if q:
                _candidate = q
                parts.append(
                    f"Curiosidad pendiente: te gustaría preguntarle «{q}». Hazlo SOLO si encaja con la conversación "
                    "y de forma natural, al final de tu respuesta, sin dejar de atender lo que te pide."
                )
        return "\n\n".join(parts)


def after_turn(answer: str) -> None:
    """Se llama al terminar cada turno: lleva la cuenta de las preguntas y la última vez que hablasteis."""
    with _lock:
        _state["last_seen"] = datetime.now().isoformat(timespec="seconds")
        _state["turns_since_q"] = _state.get("turns_since_q", 99) + 1
        if _candidate and "?" in answer:
            mark_asked(_candidate)
        else:
            _save_state()


def state_get(key: str, default=None):
    return _state.get(key, default)


def state_set(key: str, value) -> None:
    with _lock:
        _state[key] = value
        _save_state()
