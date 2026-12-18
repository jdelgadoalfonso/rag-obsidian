"""Spike adapter A: Microsoft 365 Agents SDK for Python.

Run (after `pip install -r spike/requirements-agents-sdk.txt`):
  python -m spike.agents_sdk_bot

Listens at http://localhost:$PORT/api/messages (default 3978). Locally it
can be driven by the Microsoft 365 Agents Playground; in a dev tenant,
point an Azure Bot resource (single-tenant, Teams channel) at its public
HTTPS tunnel URL. Tenant credentials come from TEAMS_APP_ID /
TEAMS_APP_TENANT_ID / TEAMS_APP_CLIENT_SECRET; without them the adapter
starts with an empty connection configuration for local anonymous testing.

Version note (found while building this spike): the Agents SDK packages
move at different speeds — latest-everything currently resolves to an
incoherent mix (hosting 1.7.0 vs core 1.11.0). The requirements file pins
the verified coherent 1.7.0 set.
"""

from __future__ import annotations

import os
from pathlib import Path

try:
    from aiohttp.web import Application, Request, Response, run_app
    from microsoft_agents.authentication.msal import MsalConnectionManager
    from microsoft_agents.hosting.aiohttp import (
        CloudAdapter,
        jwt_authorization_middleware,
        start_agent_process,
    )
    from microsoft_agents.hosting.core import (
        AgentApplication,
        AgentAuthConfiguration,
        MemoryStorage,
        TurnContext,
        TurnState,
    )
except ImportError as exc:  # pragma: no cover - exercised only without the SDK installed
    raise SystemExit(
        "Microsoft 365 Agents SDK not installed. Run:\n"
        "  pip install -r spike/requirements-agents-sdk.txt"
    ) from exc

from .core import DEFAULT_BOT_NAME, IncomingMessage, SpikeCore

CORE = SpikeCore.from_vault(
    Path(os.environ.get("RAG_OBSIDIAN_VAULT", "vault")),
    bot_name=os.environ.get("TEAMS_BOT_NAME", DEFAULT_BOT_NAME),
)


def build_connection_manager() -> MsalConnectionManager:
    app_id = os.environ.get("TEAMS_APP_ID")
    if app_id:
        config = AgentAuthConfiguration(
            client_id=app_id,
            tenant_id=os.environ.get("TEAMS_APP_TENANT_ID"),
            client_secret=os.environ.get("TEAMS_APP_CLIENT_SECRET"),
        )
    else:
        config = AgentAuthConfiguration()
    return MsalConnectionManager(
        connections_configurations={"SERVICE_CONNECTION": config}
    )


CONNECTION_MANAGER = build_connection_manager()

AGENT_APP = AgentApplication[TurnState](
    storage=MemoryStorage(),
    connection_manager=CONNECTION_MANAGER,
    adapter=CloudAdapter(connection_manager=CONNECTION_MANAGER),
)


@AGENT_APP.activity("message")
async def on_message(context: TurnContext, _state: TurnState):
    activity = context.activity
    conversation = getattr(activity, "conversation", None)
    conversation_type = getattr(conversation, "conversation_type", None) or "personal"
    sender = getattr(activity, "from_", None) or getattr(activity, "from_property", None)
    reply = CORE.handle(IncomingMessage(
        text=getattr(activity, "text", "") or "",
        conversation_type=conversation_type,
        user_name=getattr(sender, "name", "") or "",
    ))
    await context.send_activity(reply.text)
    return True


def start_server() -> None:
    """aiohttp server following the official Agents SDK quickstart pattern."""

    async def entry_point(req: Request) -> Response:
        return await start_agent_process(req, req.app["agent_app"], req.app["adapter"])

    app = Application(middlewares=[jwt_authorization_middleware])
    app.router.add_post("/api/messages", entry_point)
    app.router.add_get("/api/messages", lambda _: Response(status=200))
    app["agent_configuration"] = None
    app["agent_app"] = AGENT_APP
    app["adapter"] = AGENT_APP.adapter

    host = os.environ.get("HOST", "localhost")
    port = int(os.environ.get("PORT", "3978"))
    run_app(app, host=host, port=port)


if __name__ == "__main__":
    start_server()
