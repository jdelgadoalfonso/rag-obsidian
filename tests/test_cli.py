from rag_obsidian.cli import main


def test_cli_capture_index_ask_end_to_end(tmp_path, capsys):
    vault = str(tmp_path / "vault")

    assert main([
        "capture", "--vault", vault,
        "--question", "How do I restart the staging deploy?",
        "--answer", "Run `deployctl restart staging` and wait for the health check.",
        "--tag", "deploy",
    ]) == 0
    assert main(["index", "--vault", vault]) == 0
    assert main([
        "ask", "--vault", vault,
        "How do I restart the staging deploy?",
    ]) == 0

    out = capsys.readouterr().out
    assert "deployctl restart staging" in out
    assert ".md" in out


def test_cli_ask_escalates_unknown_question(tmp_path, capsys):
    vault = str(tmp_path / "vault")
    assert main([
        "capture", "--vault", vault,
        "--question", "How do I restart the staging deploy?",
        "--answer", "Run `deployctl restart staging`.",
    ]) == 0
    assert main(["index", "--vault", vault]) == 0
    assert main(["ask", "--vault", vault, "How do I bake sourdough bread?"]) == 0

    out = capsys.readouterr().out
    assert "escalar" in out.lower()
