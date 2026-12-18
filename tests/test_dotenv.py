import os

from rag_obsidian.dotenv import load_dotenv


def test_load_dotenv_parses_comments_export_and_quotes(tmp_path, monkeypatch):
    monkeypatch.delenv("RAG_DEMO_A", raising=False)
    monkeypatch.delenv("RAG_DEMO_B", raising=False)
    monkeypatch.delenv("RAG_DEMO_C", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comentario\n"
        "\n"
        "RAG_DEMO_A=valor-simple\n"
        'export RAG_DEMO_B="con espacios"\n'
        "RAG_DEMO_C='comillas simples' # comentario inline\n"
        "linea-malformada-sin-igual\n"
        "9INVALIDO=no\n",
        encoding="utf-8",
    )

    loaded = load_dotenv(env_file)

    assert loaded["RAG_DEMO_A"] == "valor-simple"
    assert loaded["RAG_DEMO_B"] == "con espacios"
    assert loaded["RAG_DEMO_C"] == "comillas simples"
    assert os.environ["RAG_DEMO_A"] == "valor-simple"


def test_load_dotenv_shell_variable_wins_by_default(tmp_path, monkeypatch):
    monkeypatch.setenv("RAG_DEMO_A", "de-la-shell")
    env_file = tmp_path / ".env"
    env_file.write_text("RAG_DEMO_A=del-archivo\n", encoding="utf-8")

    load_dotenv(env_file)
    assert os.environ["RAG_DEMO_A"] == "de-la-shell"

    load_dotenv(env_file, override=True)
    assert os.environ["RAG_DEMO_A"] == "del-archivo"


def test_load_dotenv_missing_file_returns_empty(tmp_path):
    assert load_dotenv(tmp_path / ".env") == {}
