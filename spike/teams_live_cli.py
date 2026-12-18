"""CLI for the Teams Live personal-account spike.

Flow: launch the persistent Chromium profile (you sign in interactively
the first time), open one chat, listen to its incoming messages, and let
spike.teams_live decide. Draft mode (default) prints each proposed reply
and waits for `approve <id>` / `reject <id>` typed in this terminal;
auto mode sends only high-confidence answers, signed as automatic.

Examples:
  python -m spike.teams_live_cli --chat "usuario2" --vault examples/demo-vault
  python -m spike.teams_live_cli --chat "usuario2" --mode auto
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from rag_obsidian.dotenv import load_dotenv

from .core import SpikeCore
from .teams_live import DomMessage, TeamsLiveAdapter, format_outgoing
from .teams_live_browser import DEFAULT_PROFILE_DIR, TeamsLiveBrowser, validate_profile_dir
from .teams_live_watcher import ChatListWatcher, dom_message_from_preview, is_fresh_timestamp


def should_run_stdin_loop(stream=None) -> bool:
    """Only read approve/reject commands when stdin is an interactive TTY.

    In background/no-tty runs stdin is at EOF immediately; treating that as
    `quit` would shut the adapter down right after login. Without a TTY the
    adapter still listens (auto mode) but drafts cannot be approved.
    """
    stream = stream if stream is not None else sys.stdin
    try:
        return bool(stream.isatty())
    except Exception:
        return False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Teams Live (personal) spike adapter.")
    parser.add_argument("--vault", default="vault", help="Obsidian vault path")
    parser.add_argument("--chat", default=None, help="chat/contact name to open and listen to (required unless --watch-all)")
    parser.add_argument("--watch-all", action="store_true",
                        help="headless-friendly mode: watch the chat list and capture incoming DMs from any chat")
    parser.add_argument("--poll-seconds", type=float, default=3.0, help="chat-list poll interval in watch-all mode")
    parser.add_argument("--mode", choices=["draft", "auto"], default="draft")
    parser.add_argument("--profile-dir", default=str(DEFAULT_PROFILE_DIR))
    parser.add_argument("--owner-name", default=os.environ.get("TEAMS_OWNER_NAME", ""))
    parser.add_argument("--headless", action="store_true", help="run browser headless (login must already exist)")
    parser.add_argument("--login-timeout", type=int, default=300)
    parser.add_argument("--no-learn-from-replies", action="store_false", dest="learn_from_owner_replies",
                        help="no capturar automáticamente tus respuestas a preguntas pendientes")
    parser.add_argument("--allow-profile-in-repo", action="store_true",
                        help="allow a browser profile inside the working directory (not recommended)")
    return parser


async def async_main(args: argparse.Namespace) -> int:
    if not args.watch_all and not args.chat:
        print("Falta --chat (o usa --watch-all para capturar todos tus DM).")
        return 2
    if not args.owner_name.strip():
        print("Falta --owner-name (o TEAMS_OWNER_NAME): tu nombre visible en Teams es obligatorio "
              "para no responderte a ti mismo. Ejemplo: --owner-name \"usuario1\"")
        return 2
    try:
        profile_dir = validate_profile_dir(Path(args.profile_dir), allow_in_repo=args.allow_profile_in_repo)
    except ValueError as exc:
        print(f"Error: {exc}")
        return 2
    core = SpikeCore.from_vault(Path(args.vault))
    send_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()

    def notify(decision) -> None:
        if decision.action == "draft" and decision.draft is not None:
            draft = decision.draft
            print(f"\n[BORRADOR #{draft.id}] {draft.sender} en {draft.chat_name}: {draft.question}")
            print(format_outgoing(draft.reply))
            print(f"Escribe `approve {draft.id}` para enviarlo o `reject {draft.id}` para descartarlo.\n")
        elif decision.action == "sent":
            print(f"\n[ENVIADO] {decision.sent_text}")
        elif decision.action == "escalate_local":
            print(f"\n[ESCALADO LOCAL] {decision.reason}")
        elif decision.action == "learned":
            print(f"\n[APRENDIDO] {decision.reason}")

    adapter = TeamsLiveAdapter(
        core=core,
        owner_name=args.owner_name,
        mode=args.mode,
        send_fn=lambda chat, text: send_queue.put_nowait((chat, text)),
        notify_fn=notify,
        learn_from_owner_replies=args.learn_from_owner_replies,
    )

    browser = TeamsLiveBrowser(profile_dir=profile_dir, headless=args.headless)
    stop_event = asyncio.Event()

    async def on_payload(payload: dict) -> None:
        try:
            _handle_payload(payload)
        except Exception as exc:
            print(f"[ERROR] procesando mensaje entrante: {type(exc).__name__}: {exc}", flush=True)

    def _handle_payload(payload: dict) -> None:
        adapter.handle_dom(DomMessage(
            chat_name=args.chat,
            sender=str(payload.get("sender") or ""),
            text=str(payload.get("text") or ""),
            is_own=bool(payload.get("is_own")),
            message_id=payload.get("message_id"),
            own_source=str(payload.get("own_source") or "none"),
        ))

    async def sender_loop() -> None:
        while True:
            chat_name, text = await send_queue.get()
            if not args.watch_all and chat_name != args.chat:
                print(f"[AVISO] Mensaje para otro chat ({chat_name}) ignorado: quédate en el chat abierto.")
                continue
            if await browser.chat_header_matches(chat_name) is False:
                print(f"[AVISO] El chat abierto no parece ser {chat_name}; envío cancelado por seguridad.")
                continue
            try:
                await browser.send_message(text)
            except Exception as exc:
                print(f"[ERROR] enviando a {chat_name}: {type(exc).__name__}: {exc}", flush=True)

    async def stdin_loop() -> None:
        while not stop_event.is_set():
            try:
                line = await asyncio.to_thread(
                    input, "comando (approve <id> | reject <id> | learn <p> || <r> | quit)> "
                )
            except EOFError:
                stop_event.set()
                return
            parts = line.strip().split()
            if not parts:
                continue
            if parts[0] in {"quit", "exit"}:
                stop_event.set()
                return
            if parts[0] == "learn":
                rest = line.strip()[len("learn"):].strip()
                if "||" not in rest:
                    print("Uso: learn <pregunta> || <respuesta>")
                    continue
                reply = adapter.learn_from_terminal(rest)
                print(reply.text)
            if parts[0] == "approve" and len(parts) == 2:
                try:
                    draft_id = int(parts[1])
                except ValueError:
                    print("Uso: approve <id>")
                    continue
                if adapter.approve(draft_id) is None:
                    print(f"No existe el borrador #{draft_id}.")
            elif parts[0] == "reject" and len(parts) == 2:
                try:
                    draft_id = int(parts[1])
                except ValueError:
                    print("Uso: reject <id>")
                    continue
                print("Borrador descartado." if adapter.reject(draft_id) else f"No existe el borrador #{draft_id}.")
            else:
                print("Uso: approve <id> | reject <id> | quit")

    watcher = ChatListWatcher()

    async def watch_loop() -> None:
        items = []
        while not watcher.primed and not stop_event.is_set():
            items = await browser.list_chats()
            watcher.prime(items)  # empty snapshots do not prime (see watcher)
            if not watcher.primed:
                await asyncio.sleep(2)
        print(f"Vigilando {len(items)} chats cada {args.poll_seconds}s (DMs entrantes)…", flush=True)
        while not stop_event.is_set():
            await asyncio.sleep(args.poll_seconds)
            try:
                items = await browser.list_chats()
            except Exception as exc:
                print(f"[AVISO] Error leyendo la lista de chats: {exc}", flush=True)
                continue
            for event in watcher.observe(items):
                print(f"\n[NUEVO MENSAJE] {event.chat_name}: {event.preview[:120]}", flush=True)
                try:
                    if not await browser.open_chat_by_name(event.chat_name):
                        print(f"[AVISO] No he podido abrir el chat {event.chat_name}.", flush=True)
                        watcher.mark_seen(event.chat_name, event.preview)
                        continue
                    await asyncio.sleep(1.5)
                    await browser.scroll_to_latest()
                    payload = None
                    for _attempt in range(4):
                        payload = await browser.latest_message(event.chat_name)
                        if payload is not None:
                            break
                        await asyncio.sleep(1.5)
                        await browser.scroll_to_latest()
                except Exception as exc:
                    print(f"[AVISO] Error procesando {event.chat_name}: {exc}", flush=True)
                    continue
                if payload is None:
                    payload = dom_message_from_preview(event.chat_name, event.preview, owner_name=args.owner_name)
                    if payload is None:
                        print(f"[AVISO] Sin mensaje legible en {event.chat_name}.", flush=True)
                        watcher.mark_seen(event.chat_name, event.preview)
                        continue
                    print(f"[AVISO] Mensaje leído desde el preview de la lista en {event.chat_name}.", flush=True)
                if not is_fresh_timestamp(payload.timestamp):
                    print(f"[AVISO] Mensaje antiguo en {event.chat_name} omitido (timestamp {payload.timestamp}).", flush=True)
                    watcher.mark_seen(event.chat_name, event.preview)
                    continue
                try:
                    adapter.handle_dom(payload)
                except Exception as exc:
                    print(f"[ERROR] procesando mensaje en {event.chat_name}: {type(exc).__name__}: {exc}", flush=True)
                watcher.mark_seen(event.chat_name, event.preview)

    try:
        print("Abriendo Teams Live… si no hay sesión, inicia sesión en la ventana del navegador.", flush=True)
        await browser.launch()
        if not await browser.wait_for_login(timeout_seconds=args.login_timeout):
            print("No se detectó la sesión de Teams. Vuelve a intentarlo sin --headless e inicia sesión a mano.")
            return 2
        watch_task = None
        if args.watch_all:
            print("Modo watch-all: vigilando todos tus chats DM.", flush=True)
            watch_task = asyncio.create_task(watch_loop())
        else:
            print(f"Abriendo el chat con {args.chat}…", flush=True)
            await browser.find_chat(args.chat)
            await browser.listen(on_payload)
            print("Escuchando. En modo draft, los borradores aparecen aquí para tu aprobación.\n", flush=True)
        sender_task = asyncio.create_task(sender_loop())
        stdin_task = asyncio.create_task(stdin_loop()) if should_run_stdin_loop() else None
        if stdin_task is None:
            print("[AVISO] Sin terminal interactiva: approve/reject no disponibles en este proceso "
                  "(usa --mode auto para envío, o relanza en una terminal para aprobar borradores).")
        try:
            await stop_event.wait()
        finally:
            sender_task.cancel()
            if stdin_task is not None:
                stdin_task.cancel()
            if watch_task is not None:
                watch_task.cancel()
        return 0
    except KeyboardInterrupt:
        return 130
    finally:
        await browser.close()


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(async_main(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
