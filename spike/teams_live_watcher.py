"""Pure chat-list watching logic for headless all-DM capture.

The browser runtime snapshots the Teams Live chat list periodically; this
module diffs consecutive snapshots and emits an event only when a chat's
preview text (or unread flag) changes — i.e. a new message most likely
arrived in that conversation. The first snapshot only primes the baseline.
No browser or network access happens here; everything is unit-testable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone

from .teams_live import DomMessage


@dataclass
class ChatListItem:
    chat_name: str
    preview: str = ""
    unread: bool = False


@dataclass
class WatchEvent:
    chat_name: str
    preview: str = ""


_TIME_PREFIX_RE = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?\s+")


def dom_message_from_preview(chat_name: str, preview: str, owner_name: str = "") -> DomMessage | None:
    """Fallback: build a DomMessage from a chat-list preview.

    Preview formats observed in Teams Live: `<chat> HH:MM <text>` for other
    people's messages and `HH:MM Usted: <text>` for our own. Preview-derived
    ownership is name-based only (`own_source="name"`), so it can trigger
    questions/pending but never privileged auto-learn capture.
    """
    text = (preview or "").strip()
    if not text:
        return None
    sender = ""
    is_own = False
    own_source = "none"
    if chat_name and text.startswith(chat_name):
        sender = chat_name
        text = text[len(chat_name):].strip()
    text = _TIME_PREFIX_RE.sub("", text)
    if text.startswith("Usted:"):
        sender = owner_name or "Usted"
        is_own = True
        own_source = "name"
        text = text[len("Usted:"):].strip()
    if not text:
        return None
    return DomMessage(
        chat_name=chat_name,
        sender=sender,
        text=text,
        is_own=is_own,
        message_id=f"preview:{chat_name}:{preview}",
        own_source=own_source,
    )


def is_fresh_timestamp(timestamp: str | None, max_age_seconds: float = 900.0, now: datetime | None = None) -> bool:
    """True when an ISO timestamp is recent (or unknown/unparseable).

    Watch-all uses this to avoid answering stale last-messages when a
    chat is opened for the first time: only clearly-old messages are
    skipped; missing timestamps keep the previous behavior.
    """
    if not timestamp:
        return True
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        return True
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    return (current - parsed).total_seconds() <= max_age_seconds


class ChatListWatcher:
    def __init__(self):
        self._snapshot: dict[str, ChatListItem] = {}
        self._primed = False

    def prime(self, items: list[ChatListItem]) -> None:
        # An empty snapshot must NOT mark primed: the next non-empty
        # observe() would then emit events for every pre-existing chat.
        if not items:
            return
        self._snapshot = {item.chat_name: item for item in items if item.chat_name}
        self._primed = bool(self._snapshot)

    def mark_seen(self, chat_name: str, preview: str, unread: bool = False) -> None:
        """Baseline one chat (e.g. right after processing its latest message)."""
        self._snapshot[chat_name] = ChatListItem(chat_name=chat_name, preview=preview, unread=unread)
        self._primed = True

    @property
    def primed(self) -> bool:
        return self._primed

    def observe(self, items: list[ChatListItem]) -> list[WatchEvent]:
        if not self._primed:
            self.prime(items)
            return []
        events: list[WatchEvent] = []
        for item in items:
            if not item.chat_name:
                continue
            previous = self._snapshot.get(item.chat_name)
            changed_preview = previous is None or item.preview != previous.preview
            became_unread = bool(item.unread and not (previous.unread if previous else False))
            if (changed_preview or became_unread) and item.preview:
                events.append(WatchEvent(chat_name=item.chat_name, preview=item.preview))
            self._snapshot[item.chat_name] = item
        return events
