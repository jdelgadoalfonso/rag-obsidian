"""Local TF-IDF index over the Obsidian vault notes."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .text import build_idf, tfidf_vector, tokenize
from .vault import Note, list_notes

INDEX_VERSION = 1
MAX_SINGLE_CHUNK_ANSWER_CHARS = 1000


@dataclass
class Chunk:
    id: str
    text: str
    title: str
    question: str
    answer: str
    tags: list[str]
    path: str  # vault-relative POSIX path, used as the citation

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "text": self.text,
            "title": self.title,
            "question": self.question,
            "answer": self.answer,
            "tags": self.tags,
            "path": self.path,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Chunk":
        return cls(
            id=data["id"],
            text=data["text"],
            title=data["title"],
            question=data["question"],
            answer=data["answer"],
            tags=list(data.get("tags", [])),
            path=data["path"],
        )


@dataclass
class LoadedIndex:
    chunks: list[Chunk]
    idf: dict[str, float]
    vectors: list[dict[str, float]]


def default_index_path(vault: Path) -> Path:
    return Path(vault) / ".rag" / "index.json"


def _chunk_note(note: Note, vault: Path) -> list[Chunk]:
    relative = note.path.relative_to(vault).as_posix()
    paragraphs = [p.strip() for p in note.answer.split("\n\n") if p.strip()]
    if not paragraphs:
        paragraphs = [note.answer]

    if len(note.answer) <= MAX_SINGLE_CHUNK_ANSWER_CHARS:
        text = f"{note.question}\n{note.answer}\n{' '.join(note.tags)}"
        return [Chunk(
            id=f"{note.path.stem}#0",
            text=text,
            title=note.title,
            question=note.question,
            answer=note.answer,
            tags=note.tags,
            path=relative,
        )]

    chunks: list[Chunk] = []
    for position, paragraph in enumerate(paragraphs):
        text = f"{note.question}\n{paragraph}\n{' '.join(note.tags)}"
        chunks.append(Chunk(
            id=f"{note.path.stem}#{position}",
            text=text,
            title=note.title,
            question=note.question,
            answer=paragraph,
            tags=note.tags,
            path=relative,
        ))
    return chunks


def build_index(vault: Path, index_path: Path | None = None) -> Path:
    """Index every note under vault/notes and write the JSON index."""
    vault = Path(vault)
    notes = list_notes(vault)
    chunks: list[Chunk] = []
    for note in notes:
        chunks.extend(_chunk_note(note, vault))

    documents = [tokenize(chunk.text) for chunk in chunks]
    idf = build_idf(documents)
    vectors = [tfidf_vector(tokens, idf) for tokens in documents]

    target = Path(index_path) if index_path else default_index_path(vault)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": INDEX_VERSION,
        "chunks": [chunk.to_dict() for chunk in chunks],
        "idf": idf,
        "vectors": vectors,
    }
    temporary = target.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    temporary.replace(target)
    return target


def load_index(index_path: Path) -> LoadedIndex:
    index_path = Path(index_path)
    if not index_path.exists():
        raise FileNotFoundError(
            f"index not found: {index_path}; run `rag-obsidian index` first"
        )
    payload = json.loads(index_path.read_text(encoding="utf-8"))
    chunks = [Chunk.from_dict(item) for item in payload.get("chunks", [])]
    vectors = [
        {term: float(value) for term, value in vector.items()}
        for vector in payload.get("vectors", [])
    ]
    return LoadedIndex(
        chunks=chunks,
        idf={term: float(value) for term, value in payload.get("idf", {}).items()},
        vectors=vectors,
    )
