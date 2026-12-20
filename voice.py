"""Voz 100% local: reconocimiento con faster-whisper y síntesis con Piper."""
import io
import os
import unicodedata
import threading
import wave
from pathlib import Path

import config

_stt = None


def _add_cuda_dlls() -> None:
    """Whisper en GPU necesita cuBLAS y cuDNN de CUDA 12: se instalan con pip (nvidia-*) y
    aquí se añaden a la ruta de DLL de Windows."""
    try:
        import nvidia  # paquete de espacio de nombres de los wheels nvidia-*-cu12
    except ImportError:
        return
    for root in list(nvidia.__path__):
        for b in Path(root).glob("*/bin"):
            if hasattr(os, "add_dll_directory"):
                os.add_dll_directory(str(b))
            os.environ["PATH"] = str(b) + os.pathsep + os.environ.get("PATH", "")


_add_cuda_dlls()


def _whisper():
    global _stt
    if _stt is None:
        from faster_whisper import WhisperModel  # import perezoso: carga solo si hace falta

        _stt = WhisperModel(
            config.WHISPER_MODEL,
            device=config.WHISPER_DEVICE,
            compute_type=config.WHISPER_COMPUTE,
        )
    return _stt


_lock = threading.Lock()  # un solo modelo Whisper: las transcripciones van de una en una
HOTWORDS = "Lakro"  # sesga a Whisper hacia el nombre del agente sin forzar texto
def _hotwords() -> str:
    """Lakro + nombre del usuario + gente que conoce: Whisper acierta mucho más con nombres propios si los espera."""
    try:
        import brain

        return brain.hotwords()
    except Exception:
        return HOTWORDS


# Frases que Whisper inventa con ruido o silencio (entrenado con subtítulos de vídeos)
HALLUCINATIONS = (
    "subtitulos", "amara.org", "gracias por ver", "suscribete", "dejen sus comentarios",
    "no olvides suscribirte", "hasta la proxima", "gracias por vernos",
)


def warmup() -> None:
    """Carga Whisper e inicializa la GPU (cuDNN tarda ~20 s la primera vez) antes de la primera frase."""
    import numpy as np

    with _lock:
        try:
            list(_whisper().transcribe(np.zeros(16000, dtype="float32"), language="es", vad_filter=False)[0])
        except Exception as e:
            print(f"[voz] precarga de Whisper fallida: {e}")


def transcribe(audio_bytes: bytes, fast: bool = False) -> str:
    """Convierte audio (webm/opus o wav) en texto en español."""
    global _stt
    with _lock:
        try:
            return _run(audio_bytes, fast)
        except RuntimeError as e:
            # Falta CUDA/cuBLAS/cuDNN: se recurre a la CPU en vez de fallar
            if config.WHISPER_DEVICE == "cpu" or not any(k in str(e).lower() for k in ("cublas", "cudnn", "cuda")):
                raise
            print(f"[voz] GPU no disponible para Whisper ({e}); uso la CPU.")
            config.WHISPER_DEVICE, config.WHISPER_COMPUTE, config.WHISPER_MODEL = "cpu", "int8", "small"
            _stt = None
            return _run(audio_bytes, fast)


def _run(audio_bytes: bytes, fast: bool) -> str:
    segments, _ = _whisper().transcribe(
        io.BytesIO(audio_bytes),
        language="es",
        beam_size=2 if fast else 5,
        hotwords=_hotwords(),
        condition_on_previous_text=False,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 600, "speech_pad_ms": 400, "threshold": 0.4},
        no_speech_threshold=0.6,
    )
    parts = []
    for seg in segments:
        if seg.no_speech_prob > 0.7 and seg.avg_logprob < -0.8:
            continue  # ruido que Whisper ha convertido en texto
        parts.append(seg.text.strip())
    text = " ".join(parts).strip()
    flat = "".join(c for c in unicodedata.normalize("NFD", text.lower()) if unicodedata.category(c) != "Mn")
    return "" if any(h in flat for h in HALLUCINATIONS) else text


_voice = None
_voice_failed = False
_tts_lock = threading.Lock()


def _piper():
    """Carga la voz de Piper una sola vez (en memoria, sin lanzar procesos por frase)."""
    global _voice, _voice_failed
    if _voice is None and not _voice_failed:
        try:
            try:
                from piper_tts import PiperVoice
            except ImportError:
                from piper import PiperVoice
            _voice = PiperVoice.load(config.PIPER_VOICE)
        except Exception as e:
            _voice_failed = True
            print(f"[voz] Piper no disponible ({e}); se usará la voz del navegador.")
    return _voice


def synthesize(text: str) -> bytes | None:
    """Devuelve un WAV con la voz de Piper, o None si no hay voz (la interfaz usa la del navegador)."""
    if not text or not Path(config.PIPER_VOICE).exists():
        return None
    voice = _piper()
    if voice is None:
        return None
    buf = io.BytesIO()
    with _tts_lock, wave.open(buf, "wb") as w:
        voice.synthesize_wav(text, w)
    return buf.getvalue()
