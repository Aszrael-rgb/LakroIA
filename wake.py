"""Palabra de activación "Lakro" (se pronuncia "Lacro").

Whisper transcribe la frase corta y aquí se busca el nombre con tolerancia a variantes
(lakro, lacro, lagro, la cro, lacrow...). Si va seguido de una orden, se devuelve para ejecutarla.
"""
import re
import unicodedata
from difflib import SequenceMatcher

NAMES = ("lakro", "lacro", "lacrou")
THRESHOLD = 0.72
MAX_POS = 3  # el nombre debe aparecer entre las primeras palabras de la frase
STOP = {"claro", "macro", "clara", "claros", "claras", "lacra", "carro", "lacre", "cuatro", "lago", "lagos", "largo", "largos", "lacon", "lacrosse", "alaco"}  # palabras reales que se parecen


def _norm(word: str) -> str:
    word = unicodedata.normalize("NFD", word.lower())
    return "".join(c for c in word if c.isalnum())


def _score(candidate: str) -> float:
    return max(SequenceMatcher(None, candidate, n).ratio() for n in NAMES)


def check(text: str) -> tuple[bool, str]:
    """Devuelve (activado, resto_de_la_frase)."""
    raw = text.strip().split()
    words = [_norm(w) for w in raw]
    for i in range(min(len(words), MAX_POS)):
        # una palabra ("lacro") o dos pegadas ("la cro")
        for n in (1, 2):
            cand = "".join(words[i : i + n])
            if cand and cand not in STOP and _score(cand) >= THRESHOLD:
                rest = " ".join(raw[i + n :]).strip(" ,.;:!¡¿?")
                return True, rest
    return False, ""
