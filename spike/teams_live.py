"""Decision adapter between Teams Live DOM events and spike.core.

The browser runtime (spike/teams_live_browser.py) delivers raw DOM payloads
from the logged-in Teams Live web client; this module decides what happens:

- Own messages are ignored (avoids answering yourself and reply loops),
  except owner `/aprende ...` commands, which capture a lesson locally.
- A non-owner `/aprende` is refused: strangers cannot teach the vault.
- Draft mode (default): high-confidence answers become pending drafts that
  a human approves before anything is sent.
- Auto mode: only high-confidence answers are sent, and always signed as
  automatic. Escalations are surfaced locally and never posted in the chat.
- Duplicate DOM events (same message_id, or same chat+sender+text) are
  ignored, because MutationObservers can re-report nodes.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from rag_obsidian.vault import DuplicateQuestionError

from .core import BotReply, IncomingMessage, SpikeCore, strip_bot_mention

AUTOMATIC_FOOTER = (
    "\n\n🤖 Respuesta automática basada en la bóveda del equipo. "
    "Si no es correcta, escribe «escala» y lo derivo a una persona."
)

SendFn = Callable[[str, str], None]


@dataclass
class DomMessage:
    chat_name: str
    sender: str
    text: str
    is_own: bool = False
    message_id: str | None = None
    # Provenance of is_own: "structural" (DOM dataset/class markers) is the
    # only source trusted for privileged actions; "name" is a display-name
    # comparison and may only suppress loops, never authorize capture.
    own_source: str = "none"
    timestamp: str | None = None


@dataclass
class DraftProposal:
    id: int
    chat_name: str
    sender: str
    question: str
    reply: BotReply


@dataclass
class AdapterDecision:
    action: str  # draft | sent | escalate_local | learned | ignore
    reason: str = ""
    draft: DraftProposal | None = None
    reply: BotReply | None = None
    sent_text: str | None = None


def format_outgoing(reply: BotReply) -> str:
    text = reply.text.strip()
    if "Respuesta automática" in text:
        return text
    return text + AUTOMATIC_FOOTER


class TeamsLiveAdapter:
    def __init__(
        self,
        core: SpikeCore,
        owner_name: str = "",
        mode: str = "draft",
        send_fn: SendFn | None = None,
        notify_fn: Callable[[AdapterDecision], None] | None = None,
        learn_from_owner_replies: bool = True,
        pending_ttl_seconds: float = 7_200,
        min_answer_chars: int = 20,
    ):
        if mode not in {"draft", "auto"}:
            raise ValueError("mode must be 'draft' or 'auto'")
        if not owner_name.strip():
            # Fail closed: without an owner identity the loop guard would be
            # silently disabled and the adapter could answer its own messages.
            raise ValueError(
                "owner_name es obligatorio (tu nombre visible en Teams); "
                "sin él no se puede distinguir tus mensajes de los demás"
            )
        self.core = core
        self.owner_name = owner_name.strip().lower()
        self.mode = mode
        self.send_fn = send_fn
        self.notify_fn = notify_fn
        self.drafts: dict[int, DraftProposal] = {}
        self._next_draft_id = 1
        self._seen_keys: set[str] = set()
        self._sent_texts: set[str] = set()
        self._last_auto_send_at: float = 0.0
        self.learn_from_owner_replies = learn_from_owner_replies
        self.pending_ttl_seconds = pending_ttl_seconds
        self.min_answer_chars = min_answer_chars
        # chat_name -> (question, sender, monotonic timestamp) awaiting the owner's reply
        self.pending_questions: dict[str, tuple[str, str, float]] = {}

    def _is_own(self, message: DomMessage) -> bool:
        if message.is_own:
            return True
        return bool(self.owner_name) and message.sender.strip().lower() == self.owner_name

    def handle_dom(self, message: DomMessage) -> AdapterDecision:
        text = (message.text or "").strip()
        if not text:
            return AdapterDecision(action="ignore", reason="mensaje vacío")

        dedupe_key = message.message_id or f"{message.chat_name}|{message.sender}|{text}"
        if dedupe_key in self._seen_keys:
            return AdapterDecision(action="ignore", reason="duplicado")
        if len(self._seen_keys) > 10_000:
            self._seen_keys.clear()
        self._seen_keys.add(dedupe_key)

        # Echo suppression: ignore anything that matches a message we already
        # sent (approved draft or auto reply). This is deterministic even if
        # the DOM gives us no usable sender/is_own information.
        if self._normalize(text) in self._sent_texts:
            return AdapterDecision(action="ignore", reason="eco de un mensaje ya enviado")

        cleaned = strip_bot_mention(text, self.core.bot_name)
        wants_learn = cleaned.lower().startswith("/aprende")

        if self._is_own(message):
            if not wants_learn and message.own_source == "structural":
                learned = self._try_learn_from_owner_reply(message)
                if learned is not None:
                    return learned
            if wants_learn:
                # Privilege requires the STRUCTURAL own-marker from the page,
                # never a display-name match (anyone can be named like you).
                if not (message.is_own and message.own_source == "structural"):
                    return AdapterDecision(
                        action="ignore",
                        reason="/aprende exige marca estructural de mensaje propio; usa el comando learn en la terminal",
                    )
                reply = self.core.handle_learn_command(cleaned)
                if reply.kind == "learned":
                    self.pending_questions.pop(message.chat_name, None)
                return self._finish(AdapterDecision(
                    action="learned", reason=reply.text, reply=reply,
                ))
            return AdapterDecision(action="ignore", reason="mensaje propio")

        if wants_learn:
            return AdapterDecision(action="ignore", reason="solo el dueño puede enseñar con /aprende")

        reply = self.core.handle(IncomingMessage(
            text=cleaned,
            conversation_type="personal",
            user_name=message.sender,
        ))

        if reply.kind == "escalate":
            # Remember the unanswered question: if the owner replies in this
            # chat, that reply becomes the lesson for exactly this question.
            self.pending_questions[message.chat_name] = (cleaned, message.sender, time.monotonic())

        if reply.kind == "answer":
            self.pending_questions.pop(message.chat_name, None)
            if self.mode == "auto":
                now = time.monotonic()
                if now - self._last_auto_send_at < 10.0:
                    return self._finish(AdapterDecision(
                        action="escalate_local",
                        reason="cooldown anti-bucle: envío automático demasiado reciente",
                        reply=reply,
                    ))
                self._last_auto_send_at = now
                outgoing = format_outgoing(reply)
                self._remember_sent(reply.text)
                self._send(message.chat_name, outgoing)
                return self._finish(AdapterDecision(
                    action="sent", reply=reply, sent_text=outgoing,
                ))
            draft = DraftProposal(
                id=self._next_draft_id,
                chat_name=message.chat_name,
                sender=message.sender,
                question=text,
                reply=reply,
            )
            self._next_draft_id += 1
            self.drafts[draft.id] = draft
            return self._finish(AdapterDecision(action="draft", draft=draft, reply=reply))

        return self._finish(AdapterDecision(
            action="escalate_local",
            reason=reply.text,
            reply=reply,
        ))

    def _try_learn_from_owner_reply(self, message: DomMessage) -> AdapterDecision | None:
        """Capture the owner's reply as the answer to a pending question.

        Only called for structurally-own messages. Guards: a pending
        question must exist for this chat and be fresh (TTL), the reply
        must look like an answer (length floor, not a command), and
        duplicates update the existing note instead of failing.
        Returns None when this own message is not a learnable reply.
        """
        if not self.learn_from_owner_replies or self.core.capture_fn is None:
            return None
        pending = self.pending_questions.get(message.chat_name)
        if pending is None:
            return None
        question, sender, asked_at = pending
        if time.monotonic() - asked_at > self.pending_ttl_seconds:
            del self.pending_questions[message.chat_name]
            return None
        answer = (message.text or "").strip()
        if len(answer) < self.min_answer_chars or answer.startswith("/"):
            return None
        try:
            path = self.core.capture_fn(question, answer)
        except DuplicateQuestionError as exc:
            del self.pending_questions[message.chat_name]
            return self._finish(AdapterDecision(
                action="escalate_local",
                reason=f"tu respuesta no se ha guardado por duplicado: {exc}",
                reply=BotReply(kind="error", text=str(exc)),
            ))
        except Exception as exc:
            del self.pending_questions[message.chat_name]
            return self._finish(AdapterDecision(
                action="escalate_local",
                reason=f"tu respuesta no se ha podido guardar: {exc}",
                reply=BotReply(kind="error", text=str(exc)),
            ))
        del self.pending_questions[message.chat_name]
        try:
            self.core.reindex()
        except Exception:
            pass
        reply = BotReply(
            kind="learned",
            text=f"Aprendido de tu respuesta a {sender}: guardado en {path}. La próxima vez ya lo sabré.",
            citations=[Path(path).name],
        )
        return self._finish(AdapterDecision(action="learned", reason=reply.text, reply=reply))

    def approve(self, draft_id: int) -> str | None:
        """Send a pending draft. Returns the sent text, or None if unknown."""
        draft = self.drafts.pop(draft_id, None)
        if draft is None:
            return None
        if self.pending_questions.get(draft.chat_name, (None,))[0] == draft.question:
            del self.pending_questions[draft.chat_name]
        outgoing = format_outgoing(draft.reply)
        self._remember_sent(draft.reply.text)
        self._send(draft.chat_name, outgoing)
        return outgoing

    def reject(self, draft_id: int) -> bool:
        return self.drafts.pop(draft_id, None) is not None

    @staticmethod
    def _normalize(text: str) -> str:
        return " ".join(text.split()).strip().lower()

    def _remember_sent(self, text: str) -> None:
        self._sent_texts.add(self._normalize(text))
        if len(self._sent_texts) > 5_000:
            for stale in list(self._sent_texts)[:2_500]:
                self._sent_texts.discard(stale)

    def _send(self, chat_name: str, text: str) -> None:
        self._remember_sent(text)
        if self.send_fn is not None:
            self.send_fn(chat_name, text)

    def learn_from_terminal(self, rest: str) -> BotReply:
        """Capture a lesson from the local terminal (authenticated operator).

        Accepts the text after `learn`, e.g. `learn <pregunta> || <respuesta>`.
        This is the privileged path for teaching the vault; chat messages
        are never trusted for it based on display names alone.
        """
        command = rest if rest.lower().startswith("/aprende") else f"/aprende {rest}"
        return self.core.handle_learn_command(command)

    def _finish(self, decision: AdapterDecision) -> AdapterDecision:
        if self.notify_fn is not None:
            self.notify_fn(decision)
        return decision
