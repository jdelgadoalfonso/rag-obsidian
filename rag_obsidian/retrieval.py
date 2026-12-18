"""Retrieval over the local index plus the confidence gate."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .index import Chunk, LoadedIndex, load_index
from .text import sparse_dot, tfidf_vector, tokenize

HIGH_CONFIDENCE_THRESHOLD = 0.45
CONFLICT_MARGIN = 0.08


@dataclass
class SearchHit:
    chunk: Chunk
    score: float


@dataclass
class ConfidenceAssessment:
    level: str  # "high" or "low"
    reason: str
    top_score: float = 0.0


class Retriever:
    def __init__(self, index_path: Path):
        self.index_path = Path(index_path)
        self.index: LoadedIndex = load_index(self.index_path)

    def search(self, query: str, limit: int = 5) -> list[SearchHit]:
        query_vector = tfidf_vector(tokenize(query), self.index.idf)
        if not query_vector:
            return []
        hits: list[SearchHit] = []
        for chunk, vector in zip(self.index.chunks, self.index.vectors):
            score = sparse_dot(query_vector, vector)
            if score > 0.0:
                hits.append(SearchHit(chunk=chunk, score=score))
        hits.sort(key=lambda hit: (-hit.score, hit.chunk.path, hit.chunk.id))
        return hits[:limit]

    def assess_hits(self, hits: list[SearchHit]) -> ConfidenceAssessment:
        """Decide whether the evidence is strong enough to answer.

        High confidence requires a strong best match and no competing note
        from a different path scoring nearly as well (conflict guard).
        """
        if not hits:
            return ConfidenceAssessment("low", "no se encontró ninguna nota relevante en la bóveda")
        top = hits[0]
        if top.score < HIGH_CONFIDENCE_THRESHOLD:
            return ConfidenceAssessment(
                "low",
                f"la mejor coincidencia puntuó {top.score:.2f}, por debajo del "
                f"umbral de confianza de {HIGH_CONFIDENCE_THRESHOLD:.2f}",
                top_score=top.score,
            )
        for other in hits[1:]:
            if other.chunk.path == top.chunk.path:
                continue
            if other.score >= HIGH_CONFIDENCE_THRESHOLD and (top.score - other.score) < CONFLICT_MARGIN:
                return ConfidenceAssessment(
                    "low",
                    "hay notas en conflicto que coinciden casi igual de bien; tiene que decidir una persona",
                    top_score=top.score,
                )
            break
        return ConfidenceAssessment(
            "high",
            f"la mejor coincidencia puntuó {top.score:.2f} sin ninguna nota en conflicto",
            top_score=top.score,
        )
