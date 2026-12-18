"""Local simulator for the Teams spike core (no tenant needed).

Examples:
  python -m spike.simulator --type channel "<at>AsistenteRAG</at> ¿Cómo reinicio el despliegue de staging?"
  python -m spike.simulator --type personal "¿Cuál es la política de vacaciones?"
  python -m spike.simulator --type personal "/aprende ¿Cómo reinicio staging? || Ejecuta deployctl restart staging."

Prints the BotReply as JSON (kind, text, citations, Adaptive Card payload).
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from rag_obsidian.dotenv import load_dotenv

from .core import DEFAULT_BOT_NAME, IncomingMessage, SpikeCore, strip_bot_mention


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Simulate a Teams message against the spike core.")
    parser.add_argument("--vault", default="examples/demo-vault", help="Obsidian vault path")
    parser.add_argument(
        "--type", dest="conversation_type", default="channel",
        choices=["channel", "groupChat", "personal"],
    )
    parser.add_argument("--bot-name", default=DEFAULT_BOT_NAME)
    parser.add_argument("--user-name", default="")
    parser.add_argument("text", nargs="+", help="message text (wrap in quotes on the shell)")
    args = parser.parse_args(argv)

    core = SpikeCore.from_vault(Path(args.vault), bot_name=args.bot_name)
    raw_text = " ".join(args.text)
    # The simulator runs as the local operator, so /aprende here is a
    # trusted local command (unlike a chat message from a participant).
    if strip_bot_mention(raw_text, args.bot_name).lower().startswith("/aprende"):
        reply = core.handle_learn_command(strip_bot_mention(raw_text, args.bot_name))
    else:
        reply = core.handle(IncomingMessage(
            text=raw_text,
            conversation_type=args.conversation_type,
            user_name=args.user_name,
        ))
    print(json.dumps(asdict(reply), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
