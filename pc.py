"""Manos de Lakro: archivos, aplicaciones, procesos, sistema y consola de Windows.

Principios (la política está en config.py):
  - Leer es libre, salvo credenciales, claves y perfiles de navegador, que no se leen nunca.
  - Modificar, mover, borrar o ejecutar algo pide confirmación (lo decide tools.check) y no se
    permite en las zonas PROTECTED (Windows, Program Files, AppData, el propio proyecto...).
  - Borrar manda a la Papelera de reciclaje.
Todas las funciones devuelven texto corto, pensado para que el modelo lo cuente en voz alta.
"""
import ctypes
import fnmatch
import os
import re
import shutil
import subprocess
import time
import uuid
import webbrowser
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

import config

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

HOME = Path.home()
MAX_OUT = 4000


# ============================================================== rutas y permisos
def _known_folder(guid: str, fallback: Path) -> Path:
    """Carpeta conocida de Windows (respeta OneDrive y carpetas movidas)."""
    try:
        class GUID(ctypes.Structure):
            _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort), ("d", ctypes.c_ubyte * 8)]

        u = uuid.UUID(guid)
        g = GUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))
        buf = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(buf)) == 0:
            p = Path(buf.value)
            ctypes.windll.ole32.CoTaskMemFree(buf)
            return p
    except Exception:
        pass
    return fallback


def known_folders() -> dict[str, Path]:
    return {
        "Escritorio": _known_folder("B4BFCC3A-DB2C-424C-B029-7FE99A87C641", HOME / "Desktop"),
        "Documentos": _known_folder("FDD39AD0-238F-46AF-ADB4-6C85480369C7", HOME / "Documents"),
        "Descargas": _known_folder("374DE290-123F-4565-9164-39C4925E467B", HOME / "Downloads"),
        "Imágenes": _known_folder("33E28130-4E1E-4676-835A-98395C3BC3BB", HOME / "Pictures"),
        "Música": _known_folder("4BD8D571-6D19-48D3-BE97-422220080E43", HOME / "Music"),
        "Vídeos": _known_folder("18989B1D-99B5-455B-841C-AB7C74E4DDFC", HOME / "Videos"),
    }


_ALIASES = {
    "escritorio": "Escritorio", "desktop": "Escritorio",
    "documentos": "Documentos", "documents": "Documentos", "mis documentos": "Documentos",
    "descargas": "Descargas", "downloads": "Descargas",
    "imagenes": "Imágenes", "fotos": "Imágenes", "pictures": "Imágenes", "mis imagenes": "Imágenes",
    "musica": "Música", "music": "Música",
    "videos": "Vídeos", "mis videos": "Vídeos",
}


def _norm(text: str) -> str:
    import unicodedata

    t = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn")


def resolve(path: str) -> Path:
    """Convierte lo que dice el modelo ('Descargas/factura.pdf', '~', 'C:\\...') en una ruta absoluta."""
    raw = os.path.expandvars(str(path).strip().strip('"\'')) or "~"
    parts = re.split(r"[\\/]", raw, maxsplit=1)
    first = _norm(parts[0])
    if first in _ALIASES:
        rest = parts[1] if len(parts) > 1 else ""
        return (known_folders()[_ALIASES[first]] / rest).resolve()
    if first in ("home", "usuario", "inicio", "mi carpeta"):
        return (HOME / (parts[1] if len(parts) > 1 else "")).resolve()
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = HOME / p
    return p.resolve()


def _under(p: Path, root: Path) -> bool:
    a, b = os.path.normcase(str(p)), os.path.normcase(str(root)).rstrip("\\/")
    return a == b or a.startswith(b + os.sep)


def is_protected(p: Path) -> str | None:
    """Motivo por el que no se puede modificar esta ruta, o None si se puede."""
    if any(_under(p, r) for r in config.PROTECTED):
        return "es una zona del sistema o del propio agente"
    if p.parent == Path(p.anchor) or p == Path(p.anchor):
        return "está en la raíz del disco"
    if any(part.lower() in config.PROTECTED_NAMES for part in p.parts):
        return "es una carpeta del sistema"
    if _under(p, config.PROTECTED_USERS_DIR) and not _under(p, HOME):
        return "es el perfil de otro usuario"
    if os.path.normcase(str(p)) == os.path.normcase(str(HOME)):
        return "es tu carpeta personal completa"
    return None


def is_sensitive(p: Path) -> bool:
    parts = [x.lower() for x in p.parts]
    name = p.name.lower()
    return (
        any(x in config.SENSITIVE_PARTS for x in parts)
        or p.suffix.lower() in config.SENSITIVE_SUFFIX
        or any(name.startswith(n) or n in name for n in config.SENSITIVE_NAMES)
    )


def safe(path: str, write: bool = False) -> Path:
    """Ruta válida y permitida; lanza PermissionError con un mensaje que el modelo puede contar."""
    p = resolve(path)
    if not any(_under(p, r) for r in config.ALLOWED_ROOTS):
        raise PermissionError(f"{p} está fuera de las carpetas permitidas.")
    if is_sensitive(p):
        raise PermissionError(f"{p} puede contener credenciales o claves; no la toco.")
    if write and (why := is_protected(p)):
        raise PermissionError(f"No toco {p}: {why}.")
    return p


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


# ============================================================== archivos
def list_dir(path: str = "~") -> str:
    p = safe(path)
    if not p.is_dir():
        return f"{p} no es una carpeta."
    entries = sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
    lines = []
    for e in entries[:150]:
        if is_sensitive(e):
            continue
        try:
            lines.append(f"{e.name}/" if e.is_dir() else f"{e.name} ({_size(e.stat().st_size)})")
        except OSError:
            lines.append(e.name)
    extra = f"\n… y {len(entries) - 150} más" if len(entries) > 150 else ""
    return f"{p}\n" + ("\n".join(lines) or "(carpeta vacía)") + extra


TEXT_SUFFIX = {".txt", ".md", ".py", ".js", ".ts", ".json", ".csv", ".log", ".ini", ".cfg", ".yml", ".yaml", ".xml",
               ".html", ".css", ".bat", ".ps1", ".sh", ".sql", ".tsv", ".toml", ".c", ".cpp", ".h", ".java", ".cs", ".rtf", ""}


def read_text(path: str) -> str:
    p = safe(path)
    if not p.is_file():
        return f"{p} no es un archivo."
    if p.suffix.lower() not in TEXT_SUFFIX:
        return f"{p.name} no es un archivo de texto ({p.suffix}); puedo abrirlo con su aplicación si quieres."
    if p.stat().st_size > 1_000_000:
        return "Archivo demasiado grande para leerlo de una vez (límite 1 MB)."
    return p.read_text(encoding="utf-8", errors="replace")[:8000]


_SKIP_DIRS = {"appdata", "node_modules", ".git", "$recycle.bin", "windows", "program files", "program files (x86)",
              "programdata", ".venv", "__pycache__", "system volume information", "site-packages", "$windows.~bt"}


def _walk(root: Path, limit_s: float):
    """os.walk que se salta carpetas pesadas o de sistema y corta por tiempo."""
    t0 = time.time()
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d.lower() not in _SKIP_DIRS and not is_sensitive(Path(dirpath) / d)]
        yield Path(dirpath), files
        if time.time() - t0 > limit_s:
            return


def find_files(pattern: str, path: str = "~") -> str:
    root = safe(path)
    pat = pattern.lower() if any(c in pattern for c in "*?[") else f"*{pattern.lower()}*"
    hits = []
    for d, files in _walk(root, 20):
        for f in files + [x.name for x in d.iterdir() if x.is_dir()][:0]:
            if fnmatch.fnmatch(f.lower(), pat):
                hits.append(d / f)
                if len(hits) >= 40:
                    break
        if len(hits) >= 40:
            break
    if not hits:
        return f"No he encontrado nada que encaje con «{pattern}» en {root}."
    hits.sort(key=lambda x: x.stat().st_mtime, reverse=True)
    return "\n".join(f"{h} ({_size(h.stat().st_size)}, {datetime.fromtimestamp(h.stat().st_mtime):%d/%m/%Y})" for h in hits)


def search_text(text: str, path: str = "~") -> str:
    root = safe(path)
    needle = text.lower()
    out = []
    for d, files in _walk(root, 20):
        for f in files:
            fp = d / f
            if fp.suffix.lower() not in TEXT_SUFFIX or is_sensitive(fp):
                continue
            try:
                if fp.stat().st_size > 1_000_000:
                    continue
                for i, line in enumerate(fp.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                    if needle in line.lower():
                        out.append(f"{fp}:{i}: {line.strip()[:120]}")
                        break
            except OSError:
                continue
            if len(out) >= 25:
                return "\n".join(out)
    return "\n".join(out) or f"No encuentro «{text}» en los archivos de texto de {root}."


def file_info(path: str) -> str:
    p = safe(path)
    if not p.exists():
        return f"{p} no existe."
    st = p.stat()
    kind = "carpeta" if p.is_dir() else "archivo"
    extra = ""
    if p.is_dir():
        try:
            extra = f", {sum(1 for _ in p.iterdir())} elementos"
        except OSError:
            pass
    return f"{kind} {p}: {_size(st.st_size)}{extra}, modificado {datetime.fromtimestamp(st.st_mtime):%d/%m/%Y %H:%M}"


def make_dir(path: str) -> str:
    p = safe(path, write=True)
    p.mkdir(parents=True, exist_ok=True)
    return f"Carpeta creada: {p}"


def write_file(path: str, content: str, append: bool = False) -> str:
    p = safe(path, write=True)
    if len(content) > 200_000:
        return "Contenido demasiado grande (límite 200 KB)."
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a" if append else "w", encoding="utf-8", newline="") as f:
        f.write(content)
    return f"{'Añadido a' if append else 'Escrito'} {p} ({_size(p.stat().st_size)})"


def copy_file(src: str, dst: str) -> str:
    s, d = safe(src), safe(dst, write=True)
    if d.is_dir():
        d = d / s.name
    if s.is_dir():
        shutil.copytree(s, d, dirs_exist_ok=True)
    else:
        shutil.copy2(s, d)
    return f"Copiado a {d}"


def move_file(src: str, dst: str) -> str:
    s, d = safe(src, write=True), safe(dst, write=True)
    if d.is_dir():
        d = d / s.name
    d.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(s), str(d))
    return f"Movido a {d}"


def delete_file(path: str) -> str:
    p = safe(path, write=True)
    if not p.exists():
        return f"{p} no existe."
    import send2trash

    send2trash.send2trash(str(p))
    return f"{p.name} enviado a la Papelera de reciclaje (se puede restaurar)."


RISKY_SUFFIX = {".exe", ".bat", ".cmd", ".ps1", ".msi", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".scr", ".com", ".lnk",
                ".reg", ".hta", ".jar", ".cpl", ".msc", ".dll", ".py", ".pyw"}


def open_path(path: str) -> str:
    p = safe(path)
    if not p.exists():
        return f"{p} no existe."
    os.startfile(str(p))  # abre con la aplicación predeterminada
    return f"Abierto: {p.name}"


def open_url(url: str) -> str:
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url.lstrip("/")
    webbrowser.open(url)
    return f"Abriendo {url} en el navegador."


# ============================================================== aplicaciones y procesos
_apps: list[tuple[str, str]] | None = None
_ALIAS_APPS = {"calculadora": "calculadora", "notas": "bloc de notas", "explorador": "explorador de archivos",
               "navegador": "edge", "terminal": "terminal", "paint": "paint", "ajustes": "configuracion"}


def _ps(script: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + script],
        capture_output=True, timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _load_apps() -> list[tuple[str, str]]:
    global _apps
    if _apps is None:
        try:
            r = _ps("Get-StartApps | ForEach-Object { $_.Name + '|' + $_.AppID }")
            rows = [l.split("|", 1) for l in r.stdout.decode("utf-8", "replace").splitlines() if "|" in l]
            _apps = [(n.strip(), a.strip()) for n, a in rows]
        except Exception:
            _apps = []
    return _apps


def _best_app(query: str) -> tuple[str, str, float] | None:
    q = _norm(query).strip()
    q = _ALIAS_APPS.get(q, q)
    best = None
    for name, appid in _load_apps():
        n = _norm(name)
        score = SequenceMatcher(None, q, n).ratio()
        if q == n:
            score = 1.0
        elif q in n or all(t in n for t in q.split()):
            score = max(score, 0.9 - 0.01 * max(0, len(n) - len(q)) / 3)
        if best is None or score > best[2]:
            best = (name, appid, score)
    return best if best and best[2] >= 0.6 else None


def list_apps(query: str = "") -> str:
    apps = _load_apps()
    if query:
        q = _norm(query)
        apps = [a for a in apps if q in _norm(a[0])]
    return ", ".join(sorted({n for n, _ in apps})[:60]) or "No encuentro aplicaciones con ese nombre."


def open_app(name: str) -> str:
    hit = _best_app(name)
    if hit is None:
        spec = config.APPS.get(_norm(name).strip())
        cmd = spec and spec.get(os.name)
        if cmd:
            subprocess.Popen(cmd)
            return f"Abriendo {name}."
        return f"No encuentro ninguna aplicación parecida a «{name}». Algunas instaladas: {list_apps()[:200]}"
    app_name, appid, _ = hit
    subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{appid}"])
    return f"Abriendo {app_name}."


_NEVER_KILL = {"system", "registry", "smss", "csrss", "wininit", "services", "lsass", "winlogon", "svchost", "dwm",
               "fontdrvhost", "explorer", "ollama", "ollama app", "python", "pythonw", "uvicorn", "claude", "powershell",
               "cmd", "conhost", "sihost", "taskhostw", "searchhost", "startmenuexperiencehost", "textinputhost"}


def _find_procs(name: str):
    q = _norm(name).replace(".exe", "").strip()
    q = _ALIAS_APPS.get(q, q)
    mine = {os.getpid(), os.getppid()}
    found: dict[str, list] = {}
    for p in psutil.process_iter(["name", "pid"]):
        try:
            pname = p.info["name"] or ""
            n = _norm(pname).replace(".exe", "")
            if p.info["pid"] in mine or n in _NEVER_KILL:
                continue
            if q and (q in n or n in q and len(n) > 3 or SequenceMatcher(None, q, n).ratio() > 0.8):
                found.setdefault(pname, []).append(p)
        except psutil.Error:
            continue
    return found


def _find_windows(name: str) -> list[str]:
    """Títulos de ventanas visibles que contienen el nombre (sirve para apps de la Tienda, cuyo proceso se llama distinto)."""
    q = _norm(name).strip()
    q = _ALIAS_APPS.get(q, q)
    titles: list[str] = []
    try:
        user32 = ctypes.windll.user32
        enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def cb(hwnd, _):
            if user32.IsWindowVisible(hwnd):
                n = user32.GetWindowTextLengthW(hwnd)
                if n:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    user32.GetWindowTextW(hwnd, buf, n + 1)
                    if q and q in _norm(buf.value) and buf.value not in titles:
                        titles.append(buf.value)
            return True

        user32.EnumWindows(enum_proc(cb), 0)
    except Exception:
        pass
    own = ("lakro", "claude")  # no cerrar la propia interfaz ni esta aplicación
    return [t for t in titles if not any(o in _norm(t) for o in own)]


def close_app(name: str) -> str:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    found = _find_procs(name)
    if found:
        for exe in found:
            # sin /F: pide cerrar la ventana con calma y la app puede preguntar si guardar
            subprocess.run(["taskkill", "/IM", exe], capture_output=True, creationflags=flags)
        time.sleep(4)
        alive = []
        for plist in found.values():
            for pr in plist:
                try:
                    if pr.is_running():
                        # Las apps de la Tienda no atienden al cierre amable y guardan su estado solas
                        if "windowsapps" in (pr.exe() or "").lower():
                            pr.kill()
                        else:
                            alive.append(pr.name())
                except psutil.Error:
                    pass
        if alive:
            return f"He pedido cerrar {', '.join(sorted(found))}, pero {', '.join(sorted(set(alive)))} sigue abierta (quizá pregunta si guardar)."
        return f"Cerrado: {', '.join(sorted(found))}."
    wins = _find_windows(name)
    if wins:
        for t in wins:
            subprocess.run(["taskkill", "/FI", f"WINDOWTITLE eq {t}"], capture_output=True, creationflags=flags)
        return f"He pedido cerrar {', '.join(wins)}."
    return f"No veo ninguna aplicación abierta que se llame «{name}»."


def list_processes(top: int = 10) -> str:
    procs = []
    for p in psutil.process_iter(["name", "memory_info", "cpu_percent"]):
        try:
            procs.append((p.info["memory_info"].rss, p.info["name"]))
        except psutil.Error:
            continue
    agg: dict[str, int] = {}
    for rss, n in procs:
        agg[n] = agg.get(n, 0) + rss
    top_n = sorted(agg.items(), key=lambda x: -x[1])[: int(top)]
    return "Procesos que más memoria usan:\n" + "\n".join(f"{n}: {_size(m)}" for n, m in top_n)


# ============================================================== sistema
def system_info() -> str:
    cpu = psutil.cpu_percent(interval=0.5)
    ram = psutil.virtual_memory()
    parts = [f"CPU al {cpu:.0f} %", f"RAM {_size(ram.used)} de {_size(ram.total)} ({ram.percent:.0f} %)"]
    for r in config.ALLOWED_ROOTS:
        try:
            u = shutil.disk_usage(r)
            parts.append(f"disco {r}: {_size(u.free)} libres de {_size(u.total)}")
        except OSError:
            pass
    bat = psutil.sensors_battery()
    if bat:
        parts.append(f"batería {bat.percent:.0f} %{' (cargando)' if bat.power_plugged else ''}")
    up = datetime.now() - datetime.fromtimestamp(psutil.boot_time())
    parts.append(f"encendido desde hace {int(up.total_seconds() // 3600)} h")
    try:
        g = subprocess.run(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
        if g:
            n, u, mu, mt, t = [x.strip() for x in g.split(",")]
            parts.append(f"GPU {n} al {u} %, {mu} de {mt} MB, {t} °C")
    except Exception:
        pass
    return "; ".join(parts)


def _volume_iface():
    from ctypes import POINTER, cast

    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

    dev = AudioUtilities.GetSpeakers()
    if hasattr(dev, "EndpointVolume"):  # pycaw reciente
        return dev.EndpointVolume
    return cast(dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))


def _key(vk: int, times: int = 1) -> None:
    for _ in range(times):
        ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
        ctypes.windll.user32.keybd_event(vk, 0, 2, 0)


def volume(action: str, level: float = 0) -> str:
    """action: get | set | up | down | mute | unmute."""
    action = _norm(action)
    try:
        v = _volume_iface()
        cur = round(v.GetMasterVolumeLevelScalar() * 100)
        if action == "get":
            return f"Volumen al {cur} %{' (silenciado)' if v.GetMute() else ''}."
        if action == "set":
            new = max(0, min(100, int(float(level))))
        elif action in ("up", "sube", "subir"):
            new = min(100, cur + (int(float(level)) or 10))
        elif action in ("down", "baja", "bajar"):
            new = max(0, cur - (int(float(level)) or 10))
        elif action in ("mute", "silencia"):
            v.SetMute(1, None)
            return "Silenciado."
        elif action in ("unmute", "activa"):
            v.SetMute(0, None)
            return "Sonido activado."
        else:
            return "Acción no válida: usa get, set, up, down, mute o unmute."
        v.SetMasterVolumeLevelScalar(new / 100, None)
        if new > 0:
            v.SetMute(0, None)
        return f"Volumen al {new} %."
    except Exception:
        # Sin pycaw: teclas multimedia (cada pulsación mueve un 2 %)
        steps = max(1, int((float(level) or 10) / 2))
        if action in ("up", "sube", "subir"):
            _key(0xAF, steps)
        elif action in ("down", "baja", "bajar"):
            _key(0xAE, steps)
        elif action in ("mute", "unmute", "silencia", "activa"):
            _key(0xAD)
        else:
            return "No puedo controlar el volumen exacto en este equipo."
        return "Hecho."


def media(action: str) -> str:
    keys = {"play_pause": 0xB3, "pausa": 0xB3, "play": 0xB3, "pause": 0xB3, "next": 0xB0, "siguiente": 0xB0,
            "prev": 0xB1, "previous": 0xB1, "anterior": 0xB1, "stop": 0xB2}
    vk = keys.get(_norm(action))
    if vk is None:
        return "Acción no válida: usa play_pause, next, prev o stop."
    _key(vk)
    return "Hecho."


def power(action: str) -> str:
    """lock | sleep | restart | shutdown | cancel. Reiniciar y apagar esperan 30 s para poder cancelar."""
    a = _norm(action)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if a in ("lock", "bloquear"):
        ctypes.windll.user32.LockWorkStation()
        return "Equipo bloqueado."
    if a in ("sleep", "suspender"):
        subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"], creationflags=flags)
        return "Suspendiendo el equipo."
    if a in ("restart", "reiniciar"):
        subprocess.run(["shutdown", "/r", "/t", "30"], creationflags=flags)
        return "El equipo se reiniciará en 30 segundos. Di «cancela el apagado» si te arrepientes."
    if a in ("shutdown", "apagar"):
        subprocess.run(["shutdown", "/s", "/t", "30"], creationflags=flags)
        return "El equipo se apagará en 30 segundos. Di «cancela el apagado» si te arrepientes."
    if a in ("cancel", "cancelar"):
        subprocess.run(["shutdown", "/a"], creationflags=flags)
        return "Apagado cancelado (si había alguno programado)."
    return "Acción no válida: usa lock, sleep, restart, shutdown o cancel."


def clipboard_get() -> str:
    r = _ps("Get-Clipboard -Raw")
    return r.stdout.decode("utf-8", "replace").strip()[:2000] or "El portapapeles está vacío."


def clipboard_set(text: str) -> str:
    subprocess.run(["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value $env:LAKRO_CLIP"],
                   env={**os.environ, "LAKRO_CLIP": text}, timeout=15,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return "Copiado al portapapeles."


# ============================================================== consola
_META = re.compile(r"[;&><`\n\r{}()]|\$\(")
_SAFE_PIPE = {"select-object", "sort-object", "where-object", "format-table", "format-list", "measure-object", "out-string",
              "select-string", "group-object", "select", "sort", "ft", "fl", "findstr", "more", "head", "tail"}


def classify_command(cmd: str) -> str:
    """'deny' (nunca), 'safe' (solo lectura, sin preguntar) o 'ask' (pide confirmación)."""
    low = cmd.lower().strip()
    if not low:
        return "deny"
    if any(re.search(p, low) for p in config.DENY_COMMANDS):
        return "deny"
    if _META.search(low):
        return "ask"
    segments = [s.strip() for s in low.split("|")]
    if not any(segments[0] == c or segments[0].startswith(c + " ") for c in config.SAFE_COMMANDS):
        return "ask"
    for seg in segments[1:]:
        if seg.split(" ")[0] not in _SAFE_PIPE:
            return "ask"
    return "safe"


def run_command(command: str, folder: str = "~") -> str:
    if classify_command(command) == "deny":
        return "Esa orden está bloqueada por seguridad y no la ejecuto."
    cwd = safe(folder)
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + command],
            capture_output=True, timeout=30, cwd=str(cwd), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return "La orden tardó más de 30 segundos y la he cortado."
    out = (r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")).strip()
    out = out[:MAX_OUT] + ("…(recortado)" if len(out) > MAX_OUT else "")
    return f"(código {r.returncode}) {out}" if r.returncode else (out or "(sin salida)")
