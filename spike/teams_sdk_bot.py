"""Spike adapter B: Microsoft Teams SDK for Python (GA since May 2026).

Run (after `pip install -r spike/requirements-teams-sdk.txt`):
  python -m spike.teams_sdk_bot

Uses the Teams-native App/on_message surface: handlers receive an
ActivityContext[MessageActivity] and reply in-thread with ctx.reply().
In a dev tenant, expose its port through a tunnel and register the same
Azure Bot / Teams app manifest as for the Agents SDK adapter — see
docs/phase2-spike-runbook.md for both flows and the comparison scorecard.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

try:
    from microsoft_teams.api import MessageActivity
    from microsoft_teams.apps import ActivityContext, App
except ImportError as exc:  # pragma: no cover - exercised only without the SDK installed
    raise SystemExit(
        "Microsoft Teams SDK not installed. Run:\n"
        "  pip install -r spike/requirements-teams-sdk.txt"
    ) from exc

from .core import DEFAULT_BOT_NAME, IncomingMessage, SpikeCore

CORE = SpikeCore.from_vault(
    Path(os.environ.get("RAG_OBSIDIAN_VAULT", "vault")),
    bot_name=os.environ.get("TEAMS_BOT_NAME", DEFAULT_BOT_NAME),
)

app = App()


@app.on_message
async def handle_message(ctx: ActivityContext[MessageActivity]):
    activity = ctx.activity
    conversation = getattr(activity, "conversation", None)
    conversation_type = getattr(conversation, "conversation_type", None) or "personal"
    sender = getattr(activity, "from_", None)
    reply = CORE.handle(IncomingMessage(
        text=getattr(activity, "text", "") or "",
        conversation_type=conversation_type,
        user_name=getattr(sender, "name", "") or "",
    ))
    await ctx.reply(reply.text)


async def main() -> None:
    port = int(os.environ.get("PORT", "3978"))
    await app.start(port)


if __name__ == "__main__":
    asyncio.run(main())
