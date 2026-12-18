from rag_obsidian.answer import ClaudeEngine, OpenAICompatibleEngine, answer_question, get_default_engine
from rag_obsidian.index import build_index
from rag_obsidian.retrieval import Retriever
from rag_obsidian.vault import capture_question


def seed_vault(tmp_path):
    vault = tmp_path / "vault"
    capture_question(
        vault,
        question="How do I restart the staging deploy?",
        answer="Run `deployctl restart staging` and wait for the green health check.",
        tags=["deploy"],
        created="2026-01-01",
    )
    capture_question(
        vault,
        question="How do I connect to the office VPN?",
        answer="Open the VPN client, choose Office profile, and complete MFA.",
        tags=["vpn"],
        created="2026-01-01",
    )
    index_path = build_index(vault)
    return vault, Retriever(index_path)


def test_search_ranks_matching_note_first(tmp_path):
    _, retriever = seed_vault(tmp_path)

    hits = retriever.search("restart staging deploy", limit=2)

    assert hits
    assert "restart the staging deploy" in hits[0].chunk.title.lower()
    assert hits[0].score > 0.3


def test_ask_answers_on_high_confidence_with_citation(tmp_path):
    _, retriever = seed_vault(tmp_path)

    result = answer_question("How do I restart the staging deploy?", retriever)

    assert result.should_answer
    assert result.confidence == "high"
    assert "deployctl restart staging" in result.answer
    assert result.citations and result.citations[0].endswith(".md")


def test_ask_escalates_on_low_confidence(tmp_path):
    _, retriever = seed_vault(tmp_path)

    result = answer_question("What is the holiday policy for contractors?", retriever)

    assert not result.should_answer
    assert result.confidence == "low"
    assert result.answer is None
    assert result.escalation_reason


def test_claude_engine_is_gated_and_grounded(tmp_path, monkeypatch):
    _, retriever = seed_vault(tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("RAG_OBSIDIAN_CLAUDE_MODEL", "test-model")
    calls = []

    def fake_transport(payload, headers):
        calls.append((payload, headers))
        return {"content": [{"type": "text", "text": "Restart it with deployctl."}]}

    engine = ClaudeEngine(transport=fake_transport)
    result = engine.answer("How do I restart the staging deploy?", retriever)

    assert result.should_answer
    assert result.answer == "Restart it with deployctl."
    payload, headers = calls[0]
    assert headers["x-api-key"] == "test-key"
    assert payload["model"] == "test-model"
    assert "deployctl restart staging" in payload["messages"][0]["content"]


def test_openai_compatible_engine_is_gated_and_grounded(tmp_path):
    _, retriever = seed_vault(tmp_path)
    calls = []

    def fake_transport(payload, headers):
        calls.append((payload, headers))
        return {"choices": [{"message": {"content": "Reiníciala con deployctl."}}]}

    engine = OpenAICompatibleEngine(
        model="test-model",
        api_key="test-token",
        base_url="https://opencode.test/v1",
        transport=fake_transport,
    )
    result = engine.answer("How do I restart the staging deploy?", retriever)

    assert result.should_answer
    assert result.answer == "Reiníciala con deployctl."
    payload, headers = calls[0]
    assert headers["Authorization"] == "Bearer test-token"
    assert headers["user-agent"].startswith("rag-obsidian/")
    assert headers["x-opencode-session"]
    assert payload["model"] == "test-model"
    assert "deployctl restart staging" in payload["messages"][1]["content"]
    assert engine.chat_url == "https://opencode.test/v1/chat/completions"


def test_openai_compatible_engine_does_not_call_model_on_low_confidence(tmp_path):
    _, retriever = seed_vault(tmp_path)
    calls = []

    def fake_transport(payload, headers):
        calls.append(payload)
        return {"choices": [{"message": {"content": "should not happen"}}]}

    engine = OpenAICompatibleEngine(model="m", api_key="k", transport=fake_transport)
    result = engine.answer("What is the holiday policy for contractors?", retriever)

    assert not result.should_answer
    assert calls == []


def test_openai_engine_session_id_is_stable_per_instance(tmp_path):
    _, retriever = seed_vault(tmp_path)
    sessions = []

    def fake_transport(payload, headers):
        sessions.append(headers["x-opencode-session"])
        return {"choices": [{"message": {"content": "ok"}}]}

    engine = OpenAICompatibleEngine(model="m", api_key="k", transport=fake_transport)
    engine.answer("How do I restart the staging deploy?", retriever)
    engine.answer("How do I restart the staging deploy?", retriever)

    assert len(sessions) == 2
    assert sessions[0] and sessions[0] == sessions[1]


def test_get_default_engine_selects_openai_compatible_from_env(monkeypatch):
    monkeypatch.setenv("RAG_OBSIDIAN_ENGINE", "openai-compatible")
    monkeypatch.setenv("RAG_OBSIDIAN_LLM_MODEL", "test-model")
    monkeypatch.setenv("RAG_OBSIDIAN_LLM_API_KEY", "test-token")

    engine = get_default_engine()

    assert isinstance(engine, OpenAICompatibleEngine)
    assert engine.model == "test-model"


def test_claude_engine_does_not_call_model_on_low_confidence(tmp_path, monkeypatch):
    _, retriever = seed_vault(tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    calls = []

    def fake_transport(payload, headers):
        calls.append(payload)
        return {"content": [{"type": "text", "text": "should not happen"}]}

    engine = ClaudeEngine(transport=fake_transport)
    result = engine.answer("What is the holiday policy for contractors?", retriever)

    assert not result.should_answer
    assert calls == []
