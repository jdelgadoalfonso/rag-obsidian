from pathlib import Path

import pytest

from spike.teams_live_browser import TeamsLiveBrowser
from spike.teams_live_cli import build_parser
from spike.teams_live_watcher import ChatListItem, ChatListWatcher, dom_message_from_preview, is_fresh_timestamp


def test_first_observe_only_primes_baseline():
    watcher = ChatListWatcher()
    events = watcher.observe([ChatListItem("usuario2", "hola", unread=True)])
    assert events == []


def test_prime_with_empty_snapshot_does_not_prime():
    watcher = ChatListWatcher()
    watcher.prime([])

    assert watcher.primed is False
    # First non-empty observe only primes, so no stale burst of events.
    assert watcher.observe([ChatListItem("usuario2", "viejo")]) == []
    assert watcher.primed is True


def test_dom_message_from_preview_other_person():
    msg = dom_message_from_preview(
        "usuario2",
        "usuario2 18:47 ¿cómo me conecto a la VPN de la oficina?",
        owner_name="usuario1",
    )

    assert msg is not None
    assert msg.sender == "usuario2"
    assert msg.text == "¿cómo me conecto a la VPN de la oficina?"
    assert msg.is_own is False


def test_dom_message_from_preview_own_message_is_name_only():
    msg = dom_message_from_preview(
        "usuario2",
        "18:48 Usted: Abre el cliente VPN y completa MFA.",
        owner_name="usuario1",
    )

    assert msg is not None
    assert msg.sender == "usuario1"
    assert msg.is_own is True
    assert msg.own_source == "name"  # never structural -> cannot auto-learn
    assert msg.text.startswith("Abre el cliente VPN")


def test_is_fresh_timestamp():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    assert is_fresh_timestamp("2026-12-17T11:50:00Z", now=now) is True
    assert is_fresh_timestamp("2020-01-01T00:00:00Z", now=now) is False
    assert is_fresh_timestamp(None, now=now) is True
    assert is_fresh_timestamp("no-es-fecha", now=now) is True


def test_preview_change_emits_event():
    watcher = ChatListWatcher()
    watcher.prime([ChatListItem("usuario2", "hola")])

    events = watcher.observe([ChatListItem("usuario2", "¿y la VPN?")])

    assert len(events) == 1
    assert events[0].chat_name == "usuario2"
    assert events[0].preview == "¿y la VPN?"


def test_unchanged_snapshot_emits_nothing():
    watcher = ChatListWatcher()
    watcher.prime([ChatListItem("usuario2", "hola")])
    assert watcher.observe([ChatListItem("usuario2", "hola")]) == []


def test_new_chat_after_priming_emits():
    watcher = ChatListWatcher()
    watcher.prime([ChatListItem("usuario2", "hola")])

    events = watcher.observe([
        ChatListItem("usuario2", "hola"),
        ChatListItem("Bob", "buenas"),
    ])

    assert [e.chat_name for e in events] == ["Bob"]


def test_unread_flip_with_same_preview_emits():
    watcher = ChatListWatcher()
    watcher.prime([ChatListItem("usuario2", "hola", unread=False)])

    events = watcher.observe([ChatListItem("usuario2", "hola", unread=True)])

    assert len(events) == 1


def test_mark_seen_prevents_reemit():
    watcher = ChatListWatcher()
    watcher.prime([ChatListItem("usuario2", "hola")])
    watcher.observe([ChatListItem("usuario2", "nuevo")])
    watcher.mark_seen("usuario2", "nuevo")

    assert watcher.observe([ChatListItem("usuario2", "nuevo")]) == []


class StubPage:
    """Page double whose evaluate() answers by script marker."""

    def __init__(self, list_payload, latest_payload):
        self._list = list_payload
        self._latest = latest_payload
        self.url = "https://teams.live.com/v2/"

    async def evaluate(self, script, arg=None):
        if "chat-list-extract" in script:
            return self._list
        if "latest-message-extract" in script:
            return self._latest
        if "open-chat-by-name" in script:
            return True
        return None

    def locator(self, selector):
        raise AssertionError("not used in watcher browser tests")


@pytest.mark.asyncio
async def test_browser_list_chats_parses_items():
    browser = TeamsLiveBrowser(profile_dir=Path("/tmp/profile-test"))
    browser._page = StubPage(
        [
            {"chat_name": "usuario2", "preview": "hola", "unread": True},
            {"chat_name": "", "preview": "skip-me", "unread": False},
            {"chat_name": "Bob", "preview": "buenas", "unread": False},
        ],
        None,
    )

    items = await browser.list_chats()

    assert [(i.chat_name, i.preview, i.unread) for i in items] == [
        ("usuario2", "hola", True),
        ("Bob", "buenas", False),
    ]


@pytest.mark.asyncio
async def test_browser_latest_message_maps_to_dom_message():
    browser = TeamsLiveBrowser(profile_dir=Path("/tmp/profile-test"))
    browser._page = StubPage(
        [],
        {
            "sender": "usuario2",
            "text": "¿Cómo reinicio staging?",
            "message_id": "42",
            "is_own": False,
            "own_source": "none",
        },
    )

    message = await browser.latest_message("usuario2")

    assert message is not None
    assert message.chat_name == "usuario2"
    assert message.sender == "usuario2"
    assert message.text == "¿Cómo reinicio staging?"
    assert message.message_id == "42"
    assert message.is_own is False


@pytest.mark.asyncio
async def test_browser_latest_message_none_when_no_text():
    browser = TeamsLiveBrowser(profile_dir=Path("/tmp/profile-test"))
    browser._page = StubPage([], {"sender": "usuario2", "text": "  "})

    assert await browser.latest_message("usuario2") is None


def test_cli_watch_all_does_not_require_chat():
    args = build_parser().parse_args(["--watch-all", "--headless"])
    assert args.watch_all is True
    assert args.chat is None
    assert args.headless is True
    assert args.poll_seconds == 3.0
