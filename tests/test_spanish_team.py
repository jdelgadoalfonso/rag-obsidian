from pathlib import Path

from rag_obsidian.answer import answer_question
from rag_obsidian.cli import main
from rag_obsidian.index import build_index
from rag_obsidian.retrieval import Retriever
from rag_obsidian.vault import capture_question, init_vault, parse_note

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_capture_and_parse_spanish_note(tmp_path):
    vault = tmp_path / "vault"
    path = capture_question(
        vault,
        question="¿Cómo reinicio el despliegue de staging?",
        answer="Ejecuta `deployctl restart staging` y espera a que la comprobación de salud esté en verde.",
        tags=["despliegue", "staging"],
        created="2026-01-01",
    )

    note = parse_note(path)
    assert note.question == "¿Cómo reinicio el despliegue de staging?"
    assert "deployctl restart staging" in note.answer
    assert note.tags == ["despliegue", "staging"]


def test_init_vault_template_is_in_spanish(tmp_path):
    vault = init_vault(tmp_path / "vault")

    template = (vault / "templates" / "qa-note.md").read_text(encoding="utf-8")
    assert "## Pregunta" in template
    assert "## Respuesta" in template


def test_legacy_english_note_still_parses(tmp_path):
    path = tmp_path / "legacy.md"
    path.write_text(
        "---\n"
        'title: "How do I restart staging?"\n'
        "source: teams\n"
        "---\n\n"
        "## Question\n\nHow do I restart staging?\n\n"
        "## Answer\n\nRun deployctl restart staging.\n",
        encoding="utf-8",
    )

    note = parse_note(path)
    assert note.question == "How do I restart staging?"
    assert note.answer == "Run deployctl restart staging."


def seed_spanish_vault(tmp_path):
    vault = tmp_path / "vault"
    capture_question(
        vault,
        question="¿Cómo reinicio el despliegue de staging?",
        answer="Ejecuta `deployctl restart staging` y espera a que la comprobación de salud esté en verde.",
        tags=["despliegue"],
        created="2026-01-01",
    )
    capture_question(
        vault,
        question="¿Cómo me conecto a la VPN de la oficina?",
        answer="Abre el cliente VPN, elige el perfil de oficina y completa la autenticación MFA.",
        tags=["vpn"],
        created="2026-01-01",
    )
    return Retriever(build_index(vault))


def test_spanish_search_and_ask_with_accents(tmp_path):
    retriever = seed_spanish_vault(tmp_path)

    hits = retriever.search("reiniciar el despliegue de staging", limit=2)
    assert hits
    assert "reinicio el despliegue" in hits[0].chunk.title.lower()

    result = answer_question("¿Cómo reinicio el despliegue de staging?", retriever)
    assert result.should_answer
    assert result.confidence == "high"
    assert "deployctl restart staging" in result.answer


def test_synonym_search_restart_finds_spanish_note(tmp_path):
    retriever = seed_spanish_vault(tmp_path)

    hits = retriever.search("restart staging deploy", limit=2)

    assert hits
    assert "reinicio el despliegue" in hits[0].chunk.title.lower()


def test_spanish_low_confidence_escalates_in_spanish(tmp_path):
    retriever = seed_spanish_vault(tmp_path)

    result = answer_question("¿Cuál es la política de vacaciones?", retriever)

    assert not result.should_answer
    assert "confianza baja" in result.escalation_reason.lower()


def test_cli_spanish_demo_vault(tmp_path, capsys):
    import shutil

    vault = tmp_path / "demo"
    (vault / "notes").mkdir(parents=True)
    source_notes = REPO_ROOT / "examples" / "demo-vault" / "notes"
    for note in source_notes.glob("*.md"):
        shutil.copy(note, vault / "notes" / note.name)

    assert main([
        "ask", "--vault", str(vault),
        "¿Cómo reinicio el despliegue de staging?",
    ]) == 0
    out = capsys.readouterr().out
    assert "deployctl restart staging" in out
    assert "Fuentes:" in out
