import json
from pathlib import Path

import pytest

from rag_obsidian.answer import AnswerResult
from rag_obsidian.vault import capture_question
from spike.core import IncomingMessage, SpikeCore, strip_bot_mention
from spike.simulator import main as simulator_main


def fake_core(captured=None):
    def ask(question):
        if "staging" in question.lower():
            return AnswerResult(
                should_answer=True,
                confidence="high",
                answer="Ejecuta deployctl restart staging.",
                citations=["notes/staging.md"],
            )
        return AnswerResult(
            should_answer=False,
            confidence="low",
            escalation_reason="confianza baja: sin evidencia",
        )

    def capture(question, answer):
        if captured is not None:
            captured.append((question, answer))
        return Path("vault/notes/staging.md")

    return SpikeCore(ask_fn=ask, capture_fn=capture, bot_name="AsistenteRAG")


def test_strip_html_and_plain_mentions():
    assert strip_bot_mention("<at>AsistenteRAG</at> hola", "AsistenteRAG") == "hola"
    assert strip_bot_mention("@AsistenteRAG hola", "AsistenteRAG") == "hola"
    assert strip_bot_mention("hola @AsistenteRAG", "AsistenteRAG") == "hola"


def test_channel_mention_high_confidence_answers_with_card():
    core = fake_core()
    reply = core.handle(IncomingMessage(
        text="<at>AsistenteRAG</at> ¿Cómo reinicio el despliegue de staging?",
        conversation_type="channel",
        user_name="usuario2",
    ))

    assert reply.kind == "answer"
    assert "deployctl restart staging" in reply.text
    assert reply.citations == ["notes/staging.md"]
    assert reply.card["type"] == "AdaptiveCard"
    assert "notes/staging.md" in json.dumps(reply.card, ensure_ascii=False)


def test_personal_dm_without_mention_also_answers():
    core = fake_core()
    reply = core.handle(IncomingMessage(
        text="¿Cómo reinicio el despliegue de staging?",
        conversation_type="personal",
        user_name="usuario2",
    ))

    assert reply.kind == "answer"


def test_unknown_question_escalates_without_answer():
    core = fake_core()
    reply = core.handle(IncomingMessage(
        text="¿Cuál es la política de vacaciones?",
        conversation_type="channel",
    ))

    assert reply.kind == "escalate"
    assert "escalo" in reply.text.lower()
    assert reply.citations == []


def test_empty_message_after_mention_gives_help():
    core = fake_core()
    reply = core.handle(IncomingMessage(text="<at>AsistenteRAG</at>"))

    assert reply.kind == "help"
    assert "learn" in reply.text


def test_aprende_from_chat_is_refused_but_learn_command_captures():
    captured = []
    core = fake_core(captured)

    refused = core.handle(IncomingMessage(
        text="/aprende ¿Cómo reinicio staging? || Ejecuta deployctl restart staging.",
        conversation_type="personal",
    ))
    assert refused.kind == "error"
    assert captured == []

    reply = core.handle_learn_command(
        "/aprende ¿Cómo reinicio staging? || Ejecuta deployctl restart staging."
    )
    assert captured == [("¿Cómo reinicio staging?", "Ejecuta deployctl restart staging.")]
    assert reply.kind == "learned"


def test_default_core_over_real_vault(tmp_path):
    vault = tmp_path / "vault"
    capture_question(
        vault,
        question="¿Cómo reinicio el despliegue de staging?",
        answer="Ejecuta deployctl restart staging y espera al verde.",
        created="2026-01-01",
    )
    core = SpikeCore.from_vault(vault, bot_name="AsistenteRAG")

    reply = core.handle(IncomingMessage(
        text="@AsistenteRAG ¿Cómo reinicio el despliegue de staging?",
        conversation_type="channel",
    ))
    assert reply.kind == "answer"
    assert "deployctl restart staging" in reply.text

    unknown = core.handle(IncomingMessage(text="¿Y la política de vacaciones?"))
    assert unknown.kind == "escalate"


def test_learned_note_answers_similar_question_without_restart(tmp_path):
    vault = tmp_path / "vault"
    capture_question(
        vault,
        question="¿Cómo reinicio el despliegue de staging?",
        answer="Ejecuta deployctl restart staging.",
        created="2026-01-01",
    )
    core = SpikeCore.from_vault(vault, bot_name="AsistenteRAG")

    learned = core.handle_learn_command(
        "/aprende ¿Cómo conecto la VPN de la oficina? || "
        "Abre el cliente VPN, elige el perfil Oficina y completa MFA."
    )
    assert learned.kind == "learned"

    reply = core.handle(IncomingMessage(text="¿Cómo me conecto a la VPN?"))
    assert reply.kind == "answer"
    assert "MFA" in reply.text


def test_simulator_cli_prints_json_reply(tmp_path, capsys):
    vault = tmp_path / "vault"
    capture_question(
        vault,
        question="¿Cómo reinicio el despliegue de staging?",
        answer="Ejecuta deployctl restart staging.",
        created="2026-01-01",
    )

    assert simulator_main([
        "--vault", str(vault),
        "--type", "channel",
        "<at>AsistenteRAG</at>",
        "¿Cómo",
        "reinicio",
        "el",
        "despliegue",
        "de",
        "staging?",
    ]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["kind"] == "answer"
    assert payload["citations"]
