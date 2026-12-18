"""Adapter-agnostic core for the Phase 2 Teams bot spike.

Both SDK adapters (Microsoft 365 Agents SDK and Microsoft Teams SDK)
normalize their incoming activity into an IncomingMessage, call
SpikeCore.handle, and send the returned BotReply back. All the actual
behavior — mention stripping, high-confidence answers with citations,
escalation, and learning from the owner's answers via /aprende — lives
here and is testable without any Teams tenant.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from rag_obsidian.answer import AnswerResult, answer_question, get_default_engine
from rag_obsidian.index import build_index, default_index_path
from rag_obsidian.retrieval import Retriever
from rag_obsidian.vault import capture_question

DEFAULT_BOT_NAME = "AsistenteRAG"

HELP_TEXT = (
    "Puedes preguntarme dudas técnicas del equipo. Ejemplos:\n"
    "- En un canal: @AsistenteRAG ¿Cómo reinicio el despliegue de staging?\n"
    "- Por privado: escríbeme la pregunta directamente.\n"
    "- Enseñarme una respuesta: la persona operadora usa learn <pregunta> || <respuesta> en la terminal local (nunca por chat)\n"
    "Solo respondo si encuentro una nota fiable en la bóveda; si no, escalo "
    "la pregunta a la persona experta en lugar de inventarme algo."
)

_AT_TAG_RE = re.compile(r"<at[^>]*>.*?</at>", re.IGNORECASE | re.DOTALL)


@dataclass
class IncomingMessage:
    text: str
    conversation_type: str = "channel"  # channel | groupChat | personal
    user_name: str = ""


@dataclass
class BotReply:
    kind: str  # answer | escalate | help | learned | error
    text: str
    citations: list[str] = field(default_factory=list)
    card: dict | None = None


def strip_bot_mention(text: str, bot_name: str) -> str:
    """Remove Teams HTML <at> mentions and plain @BotName mentions."""
    cleaned = _AT_TAG_RE.sub(" ", text or "")
    if bot_name:
        cleaned = re.sub(re.escape("@" + bot_name), " ", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip()


def _answer_card(question: str, result: AnswerResult) -> dict:
    body: list[dict] = [
        {"type": "TextBlock", "text": question, "weight": "Bolder", "wrap": True},
        {"type": "TextBlock", "text": result.answer or "", "wrap": True},
    ]
    if result.citations:
        body.append({
            "type": "FactSet",
            "facts": [{"title": "Fuentes:", "value": citation} for citation in result.citations],
        })
    return {
        "type": "AdaptiveCard",
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "version": "1.4",
        "body": body,
        "actions": [
            {"type": "Action.Submit", "title": "👍 Correcta", "data": {"feedback": "ok"}},
            {"type": "Action.Submit", "title": "👎 Corregir", "data": {"feedback": "fix"}},
        ],
    }


def _escalate_card(question: str, reason: str) -> dict:
    return {
        "type": "AdaptiveCard",
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "version": "1.4",
        "body": [
            {
                "type": "TextBlock",
                "text": f"No he encontrado una respuesta fiable para: {question}",
                "weight": "Bolder",
                "wrap": True,
            },
            {"type": "TextBlock", "text": f"Motivo: {reason}", "wrap": True},
            {
                "type": "TextBlock",
                "text": "Persona experta: responde en el hilo; la persona operadora guarda la lección "
                        "desde la terminal local con learn <pregunta> || <respuesta>.",
                "wrap": True,
            },
        ],
        "actions": [
            {"type": "Action.Submit", "title": "Lo sé yo: enseñar por terminal", "data": {"command": "learn"}},
        ],
    }


class SpikeCore:
    """One handler behind both SDK adapters.

    ask_fn(question) -> AnswerResult is our RAG backend (the existing
    rag_obsidian answer stack). capture_fn(question, answer) -> Path
    persists a learned answer into the Obsidian vault.
    """

    def __init__(self, ask_fn, capture_fn=None, bot_name: str = DEFAULT_BOT_NAME):
        self.ask_fn = ask_fn
        self.capture_fn = capture_fn
        self.bot_name = bot_name
        self._vault_path: Path | None = None
        self._reindex_holder: dict | None = None

    def reindex(self) -> bool:
        """Rebuild the vault index so newly learned notes answer immediately.

        No-op (False) for custom cores without a vault. Returns True when
        the retriever was refreshed.
        """
        if self._reindex_holder is None or self._vault_path is None:
            return False
        self._reindex_holder["retriever"] = Retriever(build_index(self._vault_path))
        return True

    @classmethod
    def from_vault(cls, vault: Path, bot_name: str = DEFAULT_BOT_NAME) -> "SpikeCore":
        vault = Path(vault)
        index_path = default_index_path(vault)
        if not index_path.exists():
            index_path = build_index(vault)
        holder = {"retriever": Retriever(index_path)}
        engine = get_default_engine()
        core = cls(
            ask_fn=lambda question: answer_question(question, holder["retriever"], engine),
            capture_fn=lambda q, a: capture_question(vault, q, a, update_existing=True),
            bot_name=bot_name,
        )
        core._vault_path = vault
        core._reindex_holder = holder
        return core

    def handle(self, message: IncomingMessage) -> BotReply:
        cleaned = strip_bot_mention(message.text, self.bot_name)
        if not cleaned:
            return BotReply(kind="help", text=HELP_TEXT)

        lowered = cleaned.lower()
        if lowered in {"/ayuda", "ayuda", "/help", "help"}:
            return BotReply(kind="help", text=HELP_TEXT)

        if lowered.startswith("/aprende"):
            # Chat messages are never an authorized channel for teaching the
            # vault (any participant could inject answers). Learning happens
            # only through handle_learn_command() from a trusted local
            # operator surface (terminal / simulator / structural-own DM).
            return BotReply(
                kind="error",
                text="No acepto /aprende desde el chat: las lecciones solo se capturan "
                     "desde la terminal local del operador (learn / simulator).",
            )

        result = self.ask_fn(cleaned)
        if result.should_answer and result.answer:
            text = result.answer
            if result.citations:
                text += "\n\nFuentes:\n" + "\n".join(f"- {c}" for c in result.citations)
            return BotReply(
                kind="answer",
                text=text,
                citations=list(result.citations),
                card=_answer_card(cleaned, result),
            )

        reason = result.escalation_reason or "confianza baja"
        return BotReply(
            kind="escalate",
            text=(
                f"No he encontrado una respuesta fiable y lo escalo a la persona experta. "
                f"Motivo: {reason}. Si conoces la respuesta, la persona operadora la guarda "
                f"desde la terminal local con learn <pregunta> || <respuesta>."
            ),
            citations=[],
            card=_escalate_card(cleaned, reason),
        )

    def handle_learn_command(self, cleaned: str) -> BotReply:
        """Capture a lesson. Trusted-operator entry point only.

        Callers must authenticate the operator by other means (local
        terminal, local simulator, or a structurally-verified own message);
        this method deliberately trusts its input.
        """
        rest = cleaned[len("/aprende"):].strip() if cleaned.lower().startswith("/aprende") else cleaned.strip()
        separator = "||" if "||" in rest else ("=>" if "=>" in rest else None)
        if separator is None or self.capture_fn is None:
            return BotReply(
                kind="help",
                text=(
                    "Para enseñarme una respuesta usa: "
                    "/aprende <pregunta> || <respuesta>"
                    + ("" if self.capture_fn else " (captura no configurada en este adapter).")
                ),
            )
        question, answer = (part.strip() for part in rest.split(separator, 1))
        if not question or not answer:
            return BotReply(
                kind="help",
                text="Para enseñarme una respuesta usa: /aprende <pregunta> || <respuesta>",
            )
        try:
            path = self.capture_fn(question, answer)
        except Exception as exc:  # duplicate, secret-like, validation
            return BotReply(kind="error", text=f"No lo he guardado: {exc}")
        self.reindex()
        return BotReply(
            kind="learned",
            text=f"Guardado en la bóveda: {path}. Ya lo sabré la próxima vez.",
            citations=[Path(path).name],
        )
