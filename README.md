# Lakro (se pronuncia "Lacro")

Agente de IA que vive en tu PC: modelo local con **Ollama**, voz con **Whisper** (entrada) y **Piper** (salida), memoria tipo "cerebro" en Markdown compatible con Obsidian, y "manos" para trabajar con tus archivos y aplicaciones, siempre con confirmación para lo delicado. Interfaz web con un orbe de partículas estilo JARVIS.

Todo corre en tu **PC principal**. Desde cualquier otro dispositivo (móvil, otro PC, tablet) solo abres una página web a través de **Tailscale**, una red privada: nada queda expuesto a internet.

```
[móvil / otro PC] --Tailscale (HTTPS privado)--> [PC principal: Lakro + Ollama + Whisper + Piper]
```

---

## 1. Instalación en el PC principal (Windows)

Requisitos: Windows 10/11, **Python 3.12** (no uses 3.13+: faltan paquetes), [Ollama](https://ollama.com) y, para voz rápida, una GPU NVIDIA (sin ella funciona en CPU, más lento).

```powershell
# 1. Modelo de lenguaje
ollama pull qwen2.5:7b

# 2. Entorno Python
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt

# 3. Voces de Piper (voz masculina natural)
New-Item -ItemType Directory -Force models | Out-Null
$hf = "https://huggingface.co/rhasspy/piper-voices/resolve/main/es"
Invoke-WebRequest "$hf/es_MX/claude/high/es_MX-claude-high.onnx"      -OutFile models\es_MX-claude-high.onnx
Invoke-WebRequest "$hf/es_MX/claude/high/es_MX-claude-high.onnx.json" -OutFile models\es_MX-claude-high.onnx.json
```

Arrancar:

```powershell
.\iniciar.ps1
```

Abre <http://localhost:8000> en Chrome o Edge y permite el micrófono. Para activar la voz: **aplaude dos veces** o di **"Lakro"**.

> La carpeta `brain/` (la memoria de Lakro) y `logs/` se crean solos la primera vez. No están en este repositorio a propósito: son datos personales. Puedes abrir `brain/` como vault en Obsidian.

Variables de entorno útiles (`$env:VAR="valor"`): `AGENT_MODEL`, `WHISPER_DEVICE` (`cuda`/`cpu`), `PIPER_VOICE`, `AGENT_PROACTIVE_MIN`.

---

## 2. Acceder desde otros dispositivos con Tailscale

[Tailscale](https://tailscale.com) crea una VPN privada entre **tus** dispositivos (gratis para uso personal). Lakro sigue escuchando solo en `127.0.0.1`; Tailscale lo publica con HTTPS **solo dentro de tu red privada**. El HTTPS es imprescindible: los navegadores no dejan usar el micrófono en páginas `http://` que no sean `localhost`.

### 2.1 En el PC principal (una sola vez)

1. Instala Tailscale e inicia sesión:
   ```powershell
   winget install Tailscale.Tailscale
   ```
   Abre Tailscale desde la bandeja del sistema y entra con tu cuenta (Google, Microsoft, GitHub o Apple).
2. En la consola de administración, <https://login.tailscale.com/admin/dns>:
   - Comprueba que **MagicDNS** está activado.
   - Pulsa **Enable HTTPS** (certificados) y acepta.
   - Anota el nombre de tu red, algo como `tu-red.ts.net`.
3. Arranca Lakro publicándolo en tu red privada:
   ```powershell
   .\iniciar.ps1 -Tailscale
   ```
   Equivale a ejecutar `tailscale serve --bg 8000` y luego el servidor. La dirección que verás es del tipo `https://nombre-del-pc.tu-red.ts.net`. Puedes volver a verla con:
   ```powershell
   tailscale serve status
   ```
   La configuración de `serve --bg` se mantiene aunque reinicies; solo tienes que arrancar Lakro.

### 2.2 En el móvil u otro PC

1. Instala Tailscale:
   - **Android / iPhone**: app *Tailscale* de Google Play / App Store.
   - **Windows / Mac / Linux**: <https://tailscale.com/download>.
2. Inicia sesión con **la misma cuenta** que en el PC principal.
3. Con Tailscale activado, abre en el navegador la dirección `https://nombre-del-pc.tu-red.ts.net`.
4. Permite el micrófono cuando lo pida.
5. Opcional, en el móvil: menú del navegador → **Añadir a pantalla de inicio** para tenerlo como app.

### 2.3 Para que funcione siempre

- **El PC principal debe estar encendido y sin suspender.** Evita la suspensión mientras esté enchufado:
  ```powershell
  powercfg /change standby-timeout-ac 0
  ```
- Ollama y Lakro deben estar corriendo (`.\iniciar.ps1`). Para que arranque con Windows, crea un acceso directo a `powershell -ExecutionPolicy Bypass -File "ruta\iniciar.ps1"` en `shell:startup`.
- La escucha pasiva (aplausos / "Lakro") en el móvil solo funciona **con la página abierta y la pantalla encendida**: el navegador la suspende en segundo plano. Pulsar el orbe siempre funciona.

### 2.4 Dejar de publicarlo

```powershell
tailscale serve reset
```

### 2.5 Problemas frecuentes

| Síntoma | Solución |
|---|---|
| La página no carga en el móvil | Comprueba que Tailscale está **conectado** en el móvil y que el PC principal aparece en <https://login.tailscale.com/admin/machines> como conectado. |
| Error de certificado / HTTPS | Falta activar **Enable HTTPS** en la consola de DNS (paso 2.1.2). |
| El micrófono no funciona | Debes entrar por `https://…ts.net`, no por una IP ni por `http://`. |
| "No se puede conectar" con la dirección correcta | Lakro no está arrancado en el PC principal. |
| Va lento | Usa `WHISPER_DEVICE=cuda`; con CPU la transcripción tarda más. |

---

## 3. Seguridad (léelo antes de compartir nada)

Lakro puede leer archivos, abrir y cerrar aplicaciones y ejecutar comandos en tu PC. Por eso:

- **Usa Tailscale Serve, nunca Tailscale Funnel ni abras puertos en el router.** Funnel publica el servicio en internet abierto, y **Lakro todavía no tiene login propio**.
- **No compartas tu tailnet** ni invites a otros dispositivos que no sean tuyos: cualquiera que alcance la página puede dar órdenes al agente (y confirmar acciones).
- Protecciones integradas:
  - Lectura libre, salvo rutas sensibles (claves, contraseñas, perfiles de navegador…), que nunca se leen.
  - Todo lo que escribe, mueve, borra o ejecuta **pide confirmación** (por voz, texto o clic).
  - Zonas protegidas (Windows, Program Files…) nunca se modifican; borrar envía a la Papelera.
  - Comandos peligrosos (`format`, etc.) bloqueados siempre.
  - El contenido de webs y archivos se trata como datos, nunca como órdenes.
  - Todo queda registrado en `logs/acciones.log`.
- Pendiente de añadir: login con contraseña y un "modo remoto" que desactive las herramientas más peligrosas cuando te conectas desde fuera de casa.

---

## 4. Estructura

| Archivo | Función |
|---|---|
| `server.py` | Servidor FastAPI y WebSocket (texto, audio, eventos, confirmaciones) |
| `llm.py` | Agente en dos fases (ejecutor de herramientas + narrador con personalidad) |
| `tools.py` / `pc.py` | Herramientas del PC y control de permisos |
| `brain.py` / `reflect.py` | Memoria tipo cerebro (Markdown/Obsidian) y extractor de recuerdos |
| `voice.py` / `wake.py` | Whisper, Piper y detección de la palabra "Lakro" |
| `reminders.py` | Recordatorios |
| `personality.md` | Personalidad de Lakro (editable; se recarga sola) |
| `config.py` | Modelo, voces, carpetas permitidas y listas de seguridad |
| `static/` | Interfaz: orbe de partículas, HUD y escucha pasiva |
| `iniciar.ps1` | Arranque en el PC principal (con `-Tailscale` lo publica en tu red privada) |
