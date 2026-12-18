from pathlib import Path

import pytest

from rag_obsidian.answer import AnswerResult
from spike.core import SpikeCore
from spike.teams_live import DomMessage, TeamsLiveAdapter, format_outgoing
from spike.teams_live_browser import (
    DEFAULT_PROFILE_DIR,
    LISTENER_JS,
    TeamsLiveBrowser,
    validate_profile_dir,
)
from spike.teams_live_cli import build_parser, should_run_stdin_loop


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


def make_adapter(mode="draft", captured=None, sent=None, owner="usuario1", **kwargs):
    return TeamsLiveAdapter(
        core=fake_core(captured),
        owner_name=owner,
        mode=mode,
        send_fn=(lambda chat, text: sent.append((chat, text))) if sent is not None else None,
        **kwargs,
    )


def test_draft_mode_never_sends_without_approval():
    sent = []
    adapter = make_adapter(sent=sent)

    decision = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario2",
        text="¿Cómo reinicio el despliegue de staging?",
        message_id="m1",
    ))

    assert decision.action == "draft"
    assert sent == []
    assert decision.draft is not None
    assert "deployctl restart staging" in decision.draft.reply.text

    outgoing = adapter.approve(decision.draft.id)
    assert sent == [("usuario2", outgoing)]
    assert "deployctl restart staging" in outgoing
    assert "automática" in outgoing.lower()


def test_auto_mode_sends_only_high_confidence_answers():
    sent = []
    adapter = make_adapter(mode="auto", sent=sent)

    known = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario2",
        text="¿Cómo reinicio el despliegue de staging?",
        message_id="m1",
    ))
    unknown = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario2",
        text="¿Cuál es la política de vacaciones?",
        message_id="m2",
    ))

    assert known.action == "sent"
    assert unknown.action == "escalate_local"
    assert len(sent) == 1


def test_own_messages_are_ignored_to_prevent_loops():
    sent = []
    adapter = make_adapter(mode="auto", sent=sent)

    decision = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario1", text="yo mismo respondo esto", is_own=True,
    ))

    assert decision.action == "ignore"
    assert sent == []


def test_owner_aprende_captures_without_sending():
    captured, sent = [], []
    adapter = make_adapter(mode="auto", captured=captured, sent=sent)

    decision = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario1",
        text="/aprende ¿Cómo reinicio staging? || Ejecuta deployctl restart staging.",
        is_own=True, own_source="structural",
    ))

    assert decision.action == "learned"
    assert captured == [("¿Cómo reinicio staging?", "Ejecuta deployctl restart staging.")]
    assert sent == []


def test_non_owner_aprende_is_refused():
    captured, sent = [], []
    adapter = make_adapter(mode="auto", captured=captured, sent=sent)

    decision = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario2",
        text="/aprende ¿pregunta? || respuesta inventada",
    ))

    assert decision.action == "ignore"
    assert captured == []
    assert sent == []


def test_duplicate_dom_events_are_ignored():
    sent = []
    adapter = make_adapter(mode="auto", sent=sent)
    message = DomMessage(
        chat_name="usuario2", sender="usuario2",
        text="¿Cómo reinicio el despliegue de staging?",
        message_id="dup-1",
    )

    first = adapter.handle_dom(message)
    second = adapter.handle_dom(message)

    assert first.action == "sent"
    assert second.action == "ignore"
    assert len(sent) == 1


def test_reject_draft_removes_it_without_sending():
    sent = []
    adapter = make_adapter(sent=sent)
    decision = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario2",
        text="¿Cómo reinicio el despliegue de staging?",
    ))

    assert adapter.reject(decision.draft.id) is True
    assert adapter.approve(decision.draft.id) is None
    assert sent == []


def test_format_outgoing_signs_automatic_replies_once():
    from spike.core import BotReply

    reply = BotReply(kind="answer", text="Haz X.", citations=["notes/x.md"])
    once = format_outgoing(reply)
    twice = format_outgoing(BotReply(kind="answer", text=once))

    assert "automática" in once.lower()
    assert twice.count("Respuesta automática") == 1


def test_default_profile_dir_is_outside_repo():
    assert "teams-live-profile" in str(DEFAULT_PROFILE_DIR)
    assert ".local/state" in str(DEFAULT_PROFILE_DIR)


class FakeLocator:
    def __init__(self, page, label):
        self.page = page
        self.label = label
        self.first = self

    async def wait_for(self, **kwargs):
        return None

    async def count(self):
        return 1

    async def click(self, **kwargs):
        self.page.calls.append(("click", self.label))

    async def fill(self, value, **kwargs):
        self.page.calls.append(("fill", self.label, value))

    async def press(self, key, **kwargs):
        self.page.calls.append(("press", self.label, key))

    async def inner_text(self, timeout=None):
        return getattr(self.page, "header_text", "")


class FakePage:
    def __init__(self):
        self.url = "https://teams.live.com/v2/"
        self.calls = []
        self.exposed = {}
        self.evaluated = []
        self.handlers = {}

    def locator(self, selector):
        return FakeLocator(self, selector)

    def get_by_role(self, role, name=None):
        return FakeLocator(self, f"role:{role}")

    def get_by_text(self, text, exact=False):
        return FakeLocator(self, f"text:{text}")

    async def goto(self, url, **kwargs):
        self.url = url

    async def expose_function(self, name, func):
        self.exposed[name] = func

    async def evaluate(self, script, *args):
        self.evaluated.append(script)

    def on(self, event, handler):
        self.handlers[event] = handler


@pytest.mark.asyncio
async def test_browser_send_message_types_into_compose_box():
    page = FakePage()
    browser = TeamsLiveBrowser(profile_dir=Path("/tmp/profile-test"))
    browser._page = page

    await browser.send_message("hola usuario2")

    actions = [c[0] for c in page.calls]
    assert "click" in actions
    assert ("fill", page.calls[1][1], "hola usuario2") in page.calls or any(
        c[0] == "fill" and c[2] == "hola usuario2" for c in page.calls
    )


@pytest.mark.asyncio
async def test_browser_listen_injects_observer_and_exposes_callback():
    page = FakePage()
    browser = TeamsLiveBrowser(profile_dir=Path("/tmp/profile-test"))
    browser._page = page

    async def on_payload(payload):
        return None

    await browser.listen(on_payload)

    assert "ragOnTeamsMessage" in page.exposed
    assert any("MutationObserver" in script for script in page.evaluated)
    assert "framenavigated" in page.handlers


@pytest.mark.asyncio
async def test_browser_wait_for_login_when_shell_visible():
    page = FakePage()
    browser = TeamsLiveBrowser(profile_dir=Path("/tmp/profile-test"))
    browser._page = page

    assert await browser.wait_for_login(timeout_seconds=5) is True


def test_adapter_requires_owner_name():
    with pytest.raises(ValueError):
        TeamsLiveAdapter(core=fake_core(), owner_name="")


def test_sent_message_echo_is_ignored_even_without_sender_info():
    sent = []
    adapter = make_adapter(mode="auto", sent=sent)
    first = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario2",
        text="¿Cómo reinicio el despliegue de staging?", message_id="m1",
    ))
    assert first.action == "sent"
    sent_text = sent[0][1]

    echo = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="", text=sent_text, message_id="echo-1",
    ))

    assert echo.action == "ignore"
    assert len(sent) == 1


def test_owner_name_spoof_cannot_aprende_without_structural_own_marker():
    captured, sent = [], []
    adapter = make_adapter(mode="auto", captured=captured, sent=sent)

    decision = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario1",
        text="/aprende ¿pregunta? || respuesta colada", is_own=False,
    ))

    assert decision.action == "ignore"
    assert captured == []
    assert sent == []


def test_name_derived_own_cannot_aprende():
    captured, sent = [], []
    adapter = make_adapter(mode="auto", captured=captured, sent=sent)

    decision = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario1",
        text="/aprende ¿pregunta? || respuesta colada", is_own=True, own_source="name",
    ))

    assert decision.action == "ignore"
    assert captured == []
    assert sent == []


def test_mention_prefixed_aprende_from_stranger_is_refused():
    captured, sent = [], []
    adapter = make_adapter(mode="auto", captured=captured, sent=sent)

    decision = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario2",
        text="@AsistenteRAG /aprende ¿pregunta? || respuesta colada",
    ))

    assert decision.action == "ignore"
    assert captured == []
    assert sent == []


def test_auto_mode_cooldown_blocks_immediate_second_send():
    sent = []
    adapter = make_adapter(mode="auto", sent=sent)

    first = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario2",
        text="¿Cómo reinicio el despliegue de staging?", message_id="c1",
    ))
    second = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario2",
        text="¿Cómo reinicio staging otra vez?", message_id="c2",
    ))

    assert first.action == "sent"
    assert second.action == "escalate_local"
    assert len(sent) == 1


def test_auto_learns_from_structural_owner_reply_to_pending_question():
    captured, sent = [], []
    adapter = make_adapter(mode="auto", captured=captured, sent=sent)

    asked = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario2",
        text="¿Cuál es la política de vacaciones?", message_id="q1",
    ))
    assert asked.action == "escalate_local"

    learned = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario1",
        text="La política de vacaciones son 30 días laborables al año, consulta el calendario del equipo.",
        is_own=True, own_source="structural", message_id="a1",
    ))

    assert learned.action == "learned"
    assert captured == [(
        "¿Cuál es la política de vacaciones?",
        "La política de vacaciones son 30 días laborables al año, consulta el calendario del equipo.",
    )]
    assert sent == []


def test_name_derived_owner_reply_does_not_auto_learn():
    captured, sent = [], []
    adapter = make_adapter(mode="auto", captured=captured, sent=sent)
    adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario2",
        text="¿Cuál es la política de vacaciones?", message_id="q1",
    ))

    decision = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario1",
        text="La política de vacaciones son 30 días laborables al año.",
        is_own=True, own_source="name", message_id="a1",
    ))

    assert decision.action == "ignore"
    assert captured == []


def test_short_owner_reply_does_not_auto_learn():
    captured, sent = [], []
    adapter = make_adapter(mode="auto", captured=captured, sent=sent)
    adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario2",
        text="¿Cuál es la política de vacaciones?", message_id="q1",
    ))

    decision = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario1", text="vale",
        is_own=True, own_source="structural", message_id="a1",
    ))

    assert decision.action == "ignore"
    assert captured == []


def test_auto_learn_disabled_by_flag():
    captured, sent = [], []
    adapter = make_adapter(mode="auto", captured=captured, sent=sent, learn_from_owner_replies=False)
    adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario2",
        text="¿Cuál es la política de vacaciones?", message_id="q1",
    ))

    decision = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario1",
        text="La política de vacaciones son 30 días laborables al año, consulta el calendario.",
        is_own=True, own_source="structural", message_id="a1",
    ))

    assert decision.action == "ignore"
    assert captured == []


def test_pending_question_expires_after_ttl():
    captured, sent = [], []
    adapter = make_adapter(mode="auto", captured=captured, sent=sent, pending_ttl_seconds=-1)
    adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario2",
        text="¿Cuál es la política de vacaciones?", message_id="q1",
    ))

    decision = adapter.handle_dom(DomMessage(
        chat_name="usuario2", sender="usuario1",
        text="La política de vacaciones son 30 días laborables al año, consulta el calendario.",
        is_own=True, own_source="structural", message_id="a1",
    ))

    assert decision.action == "ignore"
    assert captured == []


def test_terminal_learn_captures_without_sending():
    captured, sent = [], []
    adapter = make_adapter(mode="auto", captured=captured, sent=sent)

    reply = adapter.learn_from_terminal("¿pregunta? || respuesta enseñada")

    assert reply.kind == "learned"
    assert captured == [("¿pregunta?", "respuesta enseñada")]
    assert sent == []


def test_listener_js_computes_is_own():
    assert "is_own" in LISTENER_JS
    assert "ownOf" in LISTENER_JS
    assert "__ragMeName" in LISTENER_JS
    assert "own_source" in LISTENER_JS
    assert "structural" in LISTENER_JS
    # Real Teams Live markup observed in the PoC (Dec 2026):
    assert "ChatMyMessage" in LISTENER_JS
    assert 'message-author-name' in LISTENER_JS
    assert 'id^="content-"' in LISTENER_JS
    assert 'chat-pane-item' in LISTENER_JS


def test_validate_profile_dir_rejects_in_repo_paths():
    with pytest.raises(ValueError):
        validate_profile_dir(Path.cwd() / "profile")
    assert validate_profile_dir(Path("/tmp/rag-profile-test")) == Path("/tmp/rag-profile-test")


@pytest.mark.asyncio
async def test_chat_header_matches_checks_open_chat_name():
    page = FakePage()
    page.header_text = "Chat con usuario2"
    browser = TeamsLiveBrowser(profile_dir=Path("/tmp/profile-test"))
    browser._page = page

    assert await browser.chat_header_matches("usuario2") is True
    assert await browser.chat_header_matches("Bob") is False


def test_stdin_loop_only_for_interactive_terminal():
    class FakeTTY:
        def isatty(self):
            return True

    class FakePipe:
        def isatty(self):
            return False

    assert should_run_stdin_loop(FakeTTY()) is True
    assert should_run_stdin_loop(FakePipe()) is False


def test_cli_defaults_to_draft_mode():
    args = build_parser().parse_args(["--chat", "usuario2"])
    assert args.mode == "draft"
    assert args.chat == "usuario2"
