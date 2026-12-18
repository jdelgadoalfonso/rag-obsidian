"""Obsidian vault layout, note format, and Q&A capture."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .text import jaccard, slugify, tokenize

DUPLICATE_JACCARD_THRESHOLD = 0.6

_SECRET_PATTERNS = [
    re.compile(r"(api[_-]?key|password|passwd|secret|access[_-]?token)\s*[:=]", re.IGNORECASE),
    re.compile(r"\bbearer\s+[A-Za-z0-9._\-]{8,}", re.IGNORECASE),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}"),
]

NOTE_TEMPLATE = """---
title: {title}
tags: {tags}
source: {source}
status: {status}
created: {created}
question: {question}
---

# {title_text}

## Pregunta

{question_text}

## Respuesta

{answer_text}
"""


class DuplicateQuestionError(ValueError):
    """Raised when a captured question duplicates an existing note."""


class SecretLikeContentError(ValueError):
    """Raised when a captured Q&A looks like it contains a secret."""


@dataclass
class Note:
    path: Path
    title: str
    question: str
    answer: str
    tags: list[str] = field(default_factory=list)
    source: str = "manual"
    status: str = "confirmed"
    created: str = ""


def init_vault(vault: Path) -> Path:
    """Create the vault layout (idempotent; never overwrites existing notes)."""
    vault = Path(vault)
    (vault / "notes").mkdir(parents=True, exist_ok=True)
    (vault / "inbox").mkdir(parents=True, exist_ok=True)
    templates = vault / "templates"
    templates.mkdir(parents=True, exist_ok=True)
    template_path = templates / "qa-note.md"
    if not template_path.exists():
        template_path.write_text(
            NOTE_TEMPLATE.format(
                title=json.dumps("Título de la pregunta", ensure_ascii=False),
                tags='["etiqueta"]',
                source="teams",
                status="confirmed",
                created="YYYY-MM-DD",
                question=json.dumps("La pregunta tal como la hicieron", ensure_ascii=False),
                title_text="Título de la pregunta",
                question_text="La pregunta tal como la hicieron",
                answer_text="La respuesta curada.",
            ),
            encoding="utf-8",
        )
    return vault


def _parse_scalar(raw: str):
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1].strip()
        if not inner:
            return []
        values = []
        for item in inner.split(","):
            item = item.strip()
            if item.startswith('"'):
                try:
                    item = json.loads(item)
                except json.JSONDecodeError:
                    item = item.strip('"')
            values.append(item)
        return values
    if raw.startswith('"'):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw.strip('"')
    return raw


def _extract_section(body: str, headings: str | list[str]) -> str:
    """Extract a ## section by any of its known headings (Spanish first, legacy English kept)."""
    wanted = {h.lower() for h in ([headings] if isinstance(headings, str) else headings)}
    lines = body.splitlines()
    collect = False
    collected: list[str] = []
    for line in lines:
        stripped = line.strip()
        if re.match(r"^##\s+", stripped):
            if collect:
                break
            if stripped[2:].strip().lower() in wanted:
                collect = True
            continue
        if collect:
            collected.append(line)
    return "\n".join(collected).strip()


def parse_note(path: Path) -> Note:
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    metadata: dict[str, object] = {}
    body = text

    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                for line in lines[1:index]:
                    if ":" in line:
                        key, raw = line.split(":", 1)
                        metadata[key.strip()] = _parse_scalar(raw)
                body = "\n".join(lines[index + 1:])
                break

    title = str(metadata.get("title") or "")
    if not title:
        for line in body.splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
                break

    question = _extract_section(body, ["Pregunta", "Question"]) or str(metadata.get("question") or title)
    answer = _extract_section(body, ["Respuesta", "Answer"])

    tags_value = metadata.get("tags") or []
    tags = [str(tag) for tag in tags_value] if isinstance(tags_value, list) else [str(tags_value)]

    return Note(
        path=path,
        title=title or question,
        question=question.strip(),
        answer=answer.strip(),
        tags=tags,
        source=str(metadata.get("source") or "manual"),
        status=str(metadata.get("status") or "confirmed"),
        created=str(metadata.get("created") or ""),
    )


def list_notes(vault: Path) -> list[Note]:
    notes_dir = Path(vault) / "notes"
    if not notes_dir.is_dir():
        return []
    notes: list[Note] = []
    for path in sorted(notes_dir.glob("*.md")):
        try:
            notes.append(parse_note(path))
        except (OSError, UnicodeDecodeError):
            continue
    return notes


def _check_no_secrets(question: str, answer: str) -> None:
    combined = f"{question}\n{answer}"
    for pattern in _SECRET_PATTERNS:
        if pattern.search(combined):
            raise SecretLikeContentError(
                "me niego a guardar contenido que parece un secreto; quita las credenciales antes de capturarlo"
            )


def capture_question(
    vault: Path,
    question: str,
    answer: str,
    tags: list[str] | None = None,
    source: str = "teams",
    status: str = "confirmed",
    created: str | None = None,
    force: bool = False,
    update_existing: bool = False,
) -> Path:
    """Store one curated Q&A note in the vault and return its path.

    Raises DuplicateQuestionError for near-duplicate questions (unless
    force=True) and SecretLikeContentError for credential-like content.
    """
    question = question.strip()
    answer = answer.strip()
    if not question:
        raise ValueError("la pregunta no puede estar vacía")
    if not answer:
        raise ValueError("la respuesta no puede estar vacía")

    _check_no_secrets(question, answer)

    vault = init_vault(Path(vault))
    notes_dir = vault / "notes"
    question_tokens = set(tokenize(question))

    duplicate_note: Note | None = None
    for existing in list_notes(vault):
        existing_tokens = set(tokenize(existing.question)) | set(tokenize(existing.title))
        if jaccard(question_tokens, existing_tokens) >= DUPLICATE_JACCARD_THRESHOLD:
            if update_existing and duplicate_note is None:
                duplicate_note = existing
            if not force and not update_existing:
                raise DuplicateQuestionError(
                    f"la pregunta duplica la nota existente: {existing.path} (usa --force si aun así quieres guardarla o --update para actualizarla)"
                )

    clean_tags: list[str] = []
    for tag in tags or []:
        cleaned = tag.strip().lower()
        if cleaned and cleaned not in clean_tags:
            clean_tags.append(cleaned)

    today = created or date.today().isoformat()
    if update_existing and duplicate_note is not None:
        return _update_existing_note(duplicate_note, answer, clean_tags, today)

    path = notes_dir / f"{slugify(question)}.md"
    if path.exists() and update_existing:
        return _update_existing_note(parse_note(path), answer, clean_tags, today)
    if path.exists() and not force:
        raise DuplicateQuestionError(f"la nota ya existe: {path}")

    content = NOTE_TEMPLATE.format(
        title=json.dumps(question, ensure_ascii=False),
        tags=json.dumps(clean_tags, ensure_ascii=False),
        source=source,
        status=status,
        created=today,
        question=json.dumps(question, ensure_ascii=False),
        title_text=question,
        question_text=question,
        answer_text=answer,
    )
    path.write_text(content, encoding="utf-8")
    return path


def _update_existing_note(note: Note, answer: str, tags: list[str], today: str) -> Path:
    """Replace a note's answer, merging tags and preserving the old answer
    under a Historial section so updates are never destructive."""
    text = note.path.read_text(encoding="utf-8")
    merged_tags = list(note.tags)
    for tag in tags:
        if tag not in merged_tags:
            merged_tags.append(tag)

    text = re.sub(
        r"^tags:.*$",
        f"tags: {json.dumps(merged_tags, ensure_ascii=False)}",
        text,
        count=1,
        flags=re.MULTILINE,
    )
    if re.search(r"^updated:", text, flags=re.MULTILINE):
        text = re.sub(r"^updated:.*$", f"updated: {today}", text, count=1, flags=re.MULTILINE)
    else:
        text = re.sub(
            r"^(created:.*)$",
            rf"\1\nupdated: {today}",
            text,
            count=1,
            flags=re.MULTILINE,
        )

    def _replace(match: re.Match) -> str:
        return f"{match.group(1)}\n{answer.strip()}\n"

    text, replacements = re.subn(
        r"(## (?:Respuesta|Answer)\s*\n).*?(?=\n## |\Z)",
        _replace,
        text,
        count=1,
        flags=re.DOTALL,
    )
    if replacements == 0:
        text = text.rstrip() + f"\n\n## Respuesta\n\n{answer.strip()}\n"

    old_answer = note.answer.strip()
    if old_answer and old_answer != answer.strip():
        text = text.rstrip() + f"\n\n## Historial\n\n### {note.created or 'anterior'}\n\n{old_answer}\n"

    note.path.write_text(text, encoding="utf-8")
    return note.path
