import pytest

from rag_obsidian.vault import (
    DuplicateQuestionError,
    SecretLikeContentError,
    capture_question,
    parse_note,
)


def test_capture_creates_curated_obsidian_note(tmp_path):
    vault = tmp_path / "vault"
    path = capture_question(
        vault,
        question="How do I restart the staging deploy?",
        answer="Run `deployctl restart staging` and wait for the health check.",
        tags=["deploy", "staging"],
        source="teams",
        created="2026-01-01",
    )

    assert path.exists()
    assert path.parent.name == "notes"

    note = parse_note(path)
    assert note.title == "How do I restart the staging deploy?"
    assert note.question == "How do I restart the staging deploy?"
    assert "deployctl restart staging" in note.answer
    assert note.tags == ["deploy", "staging"]
    assert note.source == "teams"
    assert note.status == "confirmed"
    assert note.created == "2026-01-01"


def test_capture_rejects_near_duplicate_without_force(tmp_path):
    vault = tmp_path / "vault"
    capture_question(
        vault,
        question="How do I restart the staging deploy?",
        answer="Run `deployctl restart staging`.",
        created="2026-01-01",
    )

    with pytest.raises(DuplicateQuestionError):
        capture_question(
            vault,
            question="How can I restart the staging deploy?",
            answer="Restart it with deployctl.",
            created="2026-01-02",
        )

    assert len(list((vault / "notes").glob("*.md"))) == 1


def test_capture_rejects_secret_like_answer(tmp_path):
    vault = tmp_path / "vault"

    with pytest.raises(SecretLikeContentError):
        capture_question(
            vault,
            question="What is the service token?",
            answer="Use api_key = sk-live-1234567890abcdef for the service.",
            created="2026-01-01",
        )

    assert not (vault / "notes").exists() or not list((vault / "notes").glob("*.md"))


def test_update_existing_replaces_answer_merges_tags_and_preserves_history(tmp_path):
    vault = tmp_path / "vault"
    path = capture_question(
        vault,
        question="How do I restart the staging deploy?",
        answer="Run deployctl restart staging (old way).",
        tags=["deploy"],
        created="2026-01-01",
    )

    updated = capture_question(
        vault,
        question="How can I restart the staging deploy?",
        answer="Use deployctl restart staging v2 and wait for green.",
        tags=["staging"],
        created="2026-01-03",
        update_existing=True,
    )

    assert updated == path
    assert len(list((vault / "notes").glob("*.md"))) == 1
    note = parse_note(path)
    assert "v2" in note.answer
    assert note.tags == ["deploy", "staging"]
    text = path.read_text(encoding="utf-8")
    assert "updated: 2026-01-03" in text
    assert "Historial" in text
    assert "old way" in text


def test_capture_rejects_empty_question_or_answer(tmp_path):
    with pytest.raises(ValueError):
        capture_question(tmp_path / "vault", question="  ", answer="answer")
    with pytest.raises(ValueError):
        capture_question(tmp_path / "vault", question="question?", answer="  ")
