"""Text helpers shared by capture, indexing, and retrieval."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter

STOPWORDS = {
    # English
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does",
    "for", "from", "how", "i", "in", "is", "it", "me", "my", "of", "on",
    "or", "the", "to", "what", "when", "where", "who", "why", "with",
    "you", "your",
    # Spanish (accent-stripped: cómo -> como, cuál -> cual, dónde -> donde)
    "al", "como", "con", "cual", "cuando", "cuanto", "de", "del", "donde",
    "el", "en", "es", "esta", "este", "esto", "hay", "la", "las", "le",
    "les", "lo", "los", "me", "mi", "mis", "nos", "para", "por", "porque",
    "puedo", "que", "quien", "se", "ser", "su", "sus", "tu", "tus", "un",
    "una", "y",
}

_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Lightweight bilingual synonym bridge: when any member of a group appears,
# a synthetic `syn<group>` token is added, so Spanish and English phrasings
# of the same question retrieve each other without an embedding model.
SYNONYM_GROUPS: dict[str, set[str]] = {
    "restart": {"reiniciar", "reinicio", "reinicia", "reiniciando", "restart", "arrancar"},
    "deploy": {"desplegar", "despliegue", "deploy", "desplegando", "publicar"},
    "connect": {"conectar", "conexion", "connect", "conecta", "conectarse", "unir"},
    "password": {"contrasena", "clave", "password", "passwd"},
    "install": {"instalar", "instalacion", "install", "instala"},
    "server": {"servidor", "servidores", "server", "servers"},
    "error": {"error", "errores", "fallo", "falla", "fail"},
    "update": {"actualizar", "actualizacion", "actualiza", "update", "upgrade"},
}


def normalize_text(text: str) -> str:
    """Lowercase text and strip accents so 'cómo' and 'como' match."""
    decomposed = unicodedata.normalize("NFKD", text)
    without_accents = "".join(c for c in decomposed if not unicodedata.combining(c))
    return without_accents.lower()


def tokenize(text: str) -> list[str]:
    tokens = [
        token
        for token in _TOKEN_RE.findall(normalize_text(text))
        if len(token) > 1 and token not in STOPWORDS
    ]
    token_set = set(tokens)
    tokens.extend(
        f"syn{group}"
        for group, members in SYNONYM_GROUPS.items()
        if token_set & members
    )
    return tokens


def slugify(text: str, max_length: int = 60) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", normalize_text(text)).strip("-")
    slug = slug[:max_length].strip("-")
    return slug or "note"


def jaccard(left: set[str], right: set[str]) -> float:
    if not left and not right:
        return 0.0
    union = left | right
    if not union:
        return 0.0
    return len(left & right) / len(union)


def build_idf(documents: list[list[str]]) -> dict[str, float]:
    """Inverse document frequency over tokenized documents."""
    doc_frequency: Counter[str] = Counter()
    for document in documents:
        doc_frequency.update(set(document))
    total = len(documents)
    return {
        term: math.log((1 + total) / (1 + frequency)) + 1.0
        for term, frequency in doc_frequency.items()
    }


def tfidf_vector(tokens: list[str], idf: dict[str, float]) -> dict[str, float]:
    """L2-normalized sparse TF-IDF vector for the terms known to the index."""
    if not tokens:
        return {}
    counts = Counter(tokens)
    vector = {
        term: (1.0 + math.log(count)) * idf[term]
        for term, count in counts.items()
        if term in idf
    }
    norm = math.sqrt(sum(value * value for value in vector.values()))
    if norm == 0.0:
        return {}
    return {term: value / norm for term, value in vector.items()}


def sparse_dot(left: dict[str, float], right: dict[str, float]) -> float:
    """Dot product of two normalized sparse vectors (their cosine)."""
    if len(left) > len(right):
        left, right = right, left
    return sum(value * right.get(term, 0.0) for term, value in left.items())
