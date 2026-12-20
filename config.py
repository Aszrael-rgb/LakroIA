"""Configuración del agente. Todo se puede sobrescribir con variables de entorno."""
import os
from pathlib import Path

# --- Ollama ---------------------------------------------------------------
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
# qwen2.5:7b: herramientas nativas y mucho mejor siguiendo instrucciones. Alternativa ligera: gemma3:4b (modo JSON).
# RTX 2060 (6 GB VRAM) + 16 GB RAM: qwen2.5:7b (Q4, ~4.7 GB) también va bien.
MODEL = os.getenv("AGENT_MODEL", "qwen2.5:7b")

# --- Voz (todo local) -----------------------------------------------------
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "cuda")        # "cpu" si no hay CUDA
WHISPER_COMPUTE = os.getenv("WHISPER_COMPUTE", "int8_float16" if WHISPER_DEVICE == "cuda" else "int8")
# medium es bastante más preciso en español; en CPU sería lento, así que ahí se usa small
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "medium" if WHISPER_DEVICE == "cuda" else "small")

# Voces masculinas en español (carpeta models/): es_MX-claude-high (más natural, algo más lenta)
# y es_ES-davefx-medium (acento de España, casi instantánea).
_HERE = Path(__file__).parent
PIPER_VOICE = os.getenv("PIPER_VOICE", str(_HERE / "models" / "es_MX-claude-high.onnx"))

# --- Seguridad ------------------------------------------------------------
# Qué puede tocar el agente en el equipo:
#   - LEER y listar: cualquier disco fijo (salvo SENSITIVE, que no se lee nunca).
#   - ESCRIBIR / MOVER / BORRAR / EJECUTAR: solo fuera de PROTECTED, y SIEMPRE con confirmación tuya.
#   - Borrar manda a la Papelera de reciclaje, no elimina de verdad.
def _fixed_drives() -> list[Path]:
    if os.name != "nt":
        return [Path("/")]
    import ctypes

    mask = ctypes.windll.kernel32.GetLogicalDrives()
    out = []
    for i in range(26):
        d = f"{chr(65 + i)}:\\"
        if mask & (1 << i) and ctypes.windll.kernel32.GetDriveTypeW(d) == 3:  # 3 = disco fijo
            out.append(Path(d))
    return out


# Carpetas accesibles (separadas por ';' en Windows). Por defecto, todos los discos fijos.
ALLOWED_ROOTS = (
    [Path(p).expanduser().resolve() for p in os.environ["AGENT_ROOTS"].split(os.pathsep) if p]
    if os.getenv("AGENT_ROOTS")
    else _fixed_drives()
)

_WIN = Path(os.environ.get("SystemRoot", r"C:\Windows"))
_PF = [Path(os.environ.get(k, "")) for k in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData")]
# Nunca se modifica, mueve, borra ni se ejecuta nada aquí:
PROTECTED = [p for p in [_WIN, *_PF, _HERE, Path.home() / "AppData"] if str(p) not in ("", ".")]
PROTECTED_NAMES = {"$recycle.bin", "system volume information", "recovery", "boot", "efi"}
PROTECTED_USERS_DIR = Path(os.environ.get("SystemDrive", "C:") + "\\Users")  # perfiles de otros usuarios
# Nunca se lee (credenciales, claves, perfiles de navegador):
SENSITIVE_PARTS = {".ssh", ".gnupg", ".aws", ".azure", ".kube", "gcloud", "user data", "login data", "cookies",
                   "local state", "credentials", "protect", "keychains", "ntuser.dat", "sam", "security"}
SENSITIVE_SUFFIX = {".pem", ".key", ".pfx", ".p12", ".kdbx", ".ppk", ".ovpn"}
SENSITIVE_NAMES = ("id_rsa", "id_ed25519", ".env", ".git-credentials", ".netrc", ".npmrc", "contraseñas", "contrasenas", "passwords")

# Órdenes de consola que se ejecutan SIN preguntar (solo lectura). Todo lo demás pide confirmación.
SAFE_COMMANDS = (
    "get-childitem", "dir", "ls", "get-process", "tasklist", "get-date", "whoami", "hostname", "ipconfig", "systeminfo",
    "get-computerinfo", "get-service", "get-content", "type", "cat", "echo", "write-output", "ping", "nslookup", "where",
    "get-command", "get-volume", "get-disk", "get-psdrive", "get-netipaddress", "get-ciminstance", "get-wmiobject",
    "get-itemproperty", "test-path", "resolve-path", "get-location", "git status", "git log", "git diff", "git branch",
    "python --version", "node --version", "ollama list", "ollama ps", "nvidia-smi",
)
# Órdenes que no se ejecutan NUNCA, ni con confirmación:
DENY_COMMANDS = (
    r"(?<![-\w])(format-volume|format(\.com|\.exe)?\s+[a-z]:)", r"\bdiskpart\b", r"\bbcdedit\b", r"\bvssadmin\b.*delete", r"\bcipher\b.*/w", r"\bnet\s+user\b",
    r"\bnet\s+localgroup\b", r"\breg(\.exe)?\s+(delete|add|import)\b", r"remove-item.*(-recurse|-r)\b.*(\\\\|[a-z]:\\\\?\s*$)",
    r"\brm\s+-rf\s+/", r"\bdel\b.*\s/s\b.*[a-z]:\\\\?(\s|$)", r"\bset-executionpolicy\b", r"\bdisable-windowsoptionalfeature\b",
    r"\bstop-computer\b|\brestart-computer\b|\bshutdown\b",  # para eso está la herramienta power
    r"\binvoke-expression\b|\biex\b", r"downloadstring|downloadfile|invoke-webrequest.*\|\s*iex|\bcurl\b.*\|\s*(sh|bash|powershell)",
    r"-encodedcommand|\s-enc\s", r"\bschtasks\b.*/create", r"\bnew-service\b|\bsc(\.exe)?\s+(create|delete)\b",
)

# Lista blanca de aplicaciones que el agente puede abrir, por sistema operativo (os.name).
APPS = {
    "calculadora": {"nt": ["calc.exe"], "posix": ["gnome-calculator"]},
    "notas": {"nt": ["notepad.exe"], "posix": ["gedit"]},
    "explorador": {"nt": ["explorer.exe"], "posix": ["xdg-open", str(Path.home())]},
}

# --- Personalidad y memoria ------------------------------------------------
PERSONALITY_FILE = Path(os.getenv("AGENT_PERSONALITY", str(_HERE / "personality.md")))
BRAIN_DIR = Path(os.getenv("AGENT_BRAIN", str(_HERE / "brain")))  # vault de Obsidian
LLM_CTX = int(os.getenv("AGENT_CTX", "8192"))
# Minutos de inactividad tras los que Lakro puede tomar la iniciativa (0 = nunca)
PROACTIVE_MINUTES = int(os.getenv("AGENT_PROACTIVE_MIN", "20"))
LOG_DIR = _HERE / "logs"  # registro de auditoría de todo lo que Lakro hace en el equipo
