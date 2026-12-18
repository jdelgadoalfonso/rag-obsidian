"""Pluggable answer engines behind the confidence gate.

ExtractiveEngine answers locally from the retrieved note text and needs no
network. ClaudeEngine calls Anthropic only when explicitly configured with
the company Claude account (ANTHROPIC_API_KEY) and only after the same
confidence gate passes — low-confidence questions never reach the model.
"""

from __future__ import annotations

import json
import os
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Callable

from .retrieval import Retriever

DEFAULT_CLAUDE_MODEL = "claude-sonnet-4-5"
ANTHROPIC_MESSAGES_URL = "https://api.anthropic.com/v1/messages"

Transport = Callable[[dict, dict], dict]


class AnswerEngineError(RuntimeError):
    """Raised when a configured answer engine cannot produce an answer."""


@dataclass
class AnswerResult:
    should_answer: bool
    confidence: str
    answer: str | None = None
    citations: list[str] = field(default_factory=list)
    escalation_reason: str | None = None


def _escalate(assessment, reason_prefix: str) -> AnswerResult:
    return AnswerResult(
        should_answer=False,
        confidence=assessment.level,
        answer=None,
        citations=[],
        escalation_reason=f"{reason_prefix}: {assessment.reason}",
    )


class ExtractiveEngine:
    """Answer with the retrieved note text itself; fully offline."""

    def answer(self, question: str, retriever: Retriever) -> AnswerResult:
        hits = retriever.search(question, limit=5)
        assessment = retriever.assess_hits(hits)
        if assessment.level != "high":
            return _escalate(assessment, "confianza baja")
        top = hits[0]
        return AnswerResult(
            should_answer=True,
            confidence="high",
            answer=top.chunk.answer.strip(),
            citations=[top.chunk.path],
        )


def _grounded_sources(hits) -> str:
    return "\n\n".join(
        f"[{hit.chunk.path}]\nQ: {hit.chunk.question}\nA: {hit.chunk.answer}"
        for hit in hits
    )


def _grounded_prompt(question: str, hits) -> str:
    return (
        f"Pregunta: {question}\n\nFuentes:\n{_grounded_sources(hits)}\n\n"
        "Responde de forma concisa usando solo estas fuentes, en español."
    )


def _urllib_transport(payload: dict, headers: dict, url: str = ANTHROPIC_MESSAGES_URL) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


class ClaudeEngine:
    """Claude-backed answers, gated by retrieval confidence.

    Requires ANTHROPIC_API_KEY (the company Claude account). Construction
    without a key fails loudly instead of silently calling a personal account.
    """

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        transport: Transport | None = None,
        base_url: str | None = None,
    ):
        self.model = model or os.environ.get("RAG_OBSIDIAN_CLAUDE_MODEL") or DEFAULT_CLAUDE_MODEL
        self.api_key = api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY")
        if transport is None and not self.api_key:
            raise AnswerEngineError(
                "motor Claude seleccionado pero ANTHROPIC_API_KEY no está definida; "
                "configura primero la cuenta de Claude de empresa"
            )
        self.base_url = (
            base_url
            or os.environ.get("RAG_OBSIDIAN_ANTHROPIC_BASE_URL")
            or "https://api.anthropic.com/v1"
        ).rstrip("/")
        messages_url = f"{self.base_url}/messages"
        self.transport: Transport = transport or (
            lambda payload, headers: _urllib_transport(payload, headers, url=messages_url)
        )
        self._session_id = uuid.uuid4().hex

    def answer(self, question: str, retriever: Retriever) -> AnswerResult:
        hits = retriever.search(question, limit=3)
        assessment = retriever.assess_hits(hits)
        if assessment.level != "high":
            return _escalate(assessment, "confianza baja")

        sources_prompt = _grounded_prompt(question, hits)
        payload = {
            "model": self.model,
            "max_tokens": 1024,
            "system": (
                "Respondes a dudas técnicas del trabajo usando solo las "
                "fuentes suministradas, en español. No inventes hechos. Si "
                "las fuentes no responden a la pregunta, dilo claramente."
            ),
            "messages": [
                {
                    "role": "user",
                    "content": sources_prompt,
                }
            ],
        }
        headers = {
            "x-api-key": self.api_key or "",
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        if "opencode.ai" in self.base_url:
            # OpenCode Go gateways require an identifying UA + session id.
            headers["user-agent"] = "rag-obsidian/0.1.0"
            headers["x-opencode-session"] = self._session_id
        try:
            response = self.transport(payload, headers)
        except AnswerEngineError:
            raise
        except Exception as exc:  # network, HTTP, decode errors
            raise AnswerEngineError(f"la petición a Claude falló: {exc}") from exc

        text_blocks = [
            block.get("text", "")
            for block in response.get("content", [])
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        answer_text = "\n".join(t for t in text_blocks if t).strip()
        if not answer_text:
            raise AnswerEngineError("Claude no devolvió ningún contenido de texto")

        citations = []
        for hit in hits:
            if hit.chunk.path not in citations:
                citations.append(hit.chunk.path)
        return AnswerResult(
            should_answer=True,
            confidence="high",
            answer=answer_text,
            citations=citations,
        )


class OpenAICompatibleEngine:
    """Chat-completions engine for OpenAI-compatible gateways (e.g. OpenCode).

    Configuration is environment-only (never pass secrets through chat or
    code): RAG_OBSIDIAN_ENGINE=openai-compatible, RAG_OBSIDIAN_LLM_MODEL,
    RAG_OBSIDIAN_LLM_API_KEY (or OPENCODE_API_KEY), and optionally
    RAG_OBSIDIAN_LLM_BASE_URL (default https://api.openai.com/v1; a full
    .../chat/completions URL is also accepted). The same confidence gate
    as every other engine runs before any network call.
    """

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        transport: Transport | None = None,
        base_url: str | None = None,
    ):
        self.model = model or os.environ.get("RAG_OBSIDIAN_LLM_MODEL")
        if transport is None and not self.model:
            raise AnswerEngineError(
                "motor OpenAI-compatible seleccionado pero falta RAG_OBSIDIAN_LLM_MODEL"
            )
        self.model = self.model or ""
        self.api_key = (
            api_key
            if api_key is not None
            else os.environ.get("RAG_OBSIDIAN_LLM_API_KEY") or os.environ.get("OPENCODE_API_KEY")
        )
        if transport is None and not self.api_key:
            raise AnswerEngineError(
                "motor OpenAI-compatible seleccionado pero no hay token en el entorno; "
                "define RAG_OBSIDIAN_LLM_API_KEY u OPENCODE_API_KEY en la shell que lanza el proceso"
            )
        base = (
            base_url
            or os.environ.get("RAG_OBSIDIAN_LLM_BASE_URL")
            or "https://api.openai.com/v1"
        ).rstrip("/")
        self.chat_url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        self.transport: Transport = transport or (
            lambda payload, headers: _urllib_transport(payload, headers, url=self.chat_url)
        )
        self._session_id = uuid.uuid4().hex

    def answer(self, question: str, retriever: Retriever) -> AnswerResult:
        hits = retriever.search(question, limit=3)
        assessment = retriever.assess_hits(hits)
        if assessment.level != "high":
            return _escalate(assessment, "confianza baja")

        payload = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Respondes a dudas técnicas del trabajo usando solo las "
                        "fuentes suministradas, en español. No inventes hechos. Si "
                        "las fuentes no responden a la pregunta, dilo claramente."
                    ),
                },
                {"role": "user", "content": _grounded_prompt(question, hits)},
            ],
        }
        headers = {
            "Authorization": f"Bearer {self.api_key or ''}",
            "content-type": "application/json",
            # OpenCode Go requires an identifying UA + stable session id;
            # harmless extra headers for other OpenAI-compatible gateways.
            "user-agent": "rag-obsidian/0.1.0",
            "x-opencode-session": self._session_id,
        }
        try:
            response = self.transport(payload, headers)
        except AnswerEngineError:
            raise
        except Exception as exc:
            raise AnswerEngineError(f"la petición al LLM falló: {exc}") from exc

        answer_text = ""
        choices = response.get("choices") or []
        if choices:
            content = (choices[0].get("message") or {}).get("content")
            if isinstance(content, str):
                answer_text = content.strip()
            elif isinstance(content, list):
                answer_text = "".join(
                    str(part.get("text", ""))
                    for part in content
                    if isinstance(part, dict)
                ).strip()
        if not answer_text:
            raise AnswerEngineError("el LLM no devolvió contenido de texto")

        citations = []
        for hit in hits:
            if hit.chunk.path not in citations:
                citations.append(hit.chunk.path)
        return AnswerResult(
            should_answer=True,
            confidence="high",
            answer=answer_text,
            citations=citations,
        )


def get_default_engine():
    """External engines only on explicit opt-in; extractive by default."""
    mode = os.environ.get("RAG_OBSIDIAN_ENGINE")
    if mode == "claude":
        return ClaudeEngine()
    if mode in {"openai", "openai-compatible", "opencode"}:
        return OpenAICompatibleEngine()
    return ExtractiveEngine()


def answer_question(question: str, retriever: Retriever, engine=None) -> AnswerResult:
    return (engine or ExtractiveEngine()).answer(question, retriever)
