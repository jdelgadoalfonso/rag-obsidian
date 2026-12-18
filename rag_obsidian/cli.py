"""Command line interface: init, capture, index, search, ask."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .answer import AnswerEngineError, get_default_engine
from .dotenv import load_dotenv
from .index import build_index, default_index_path, load_index
from .retrieval import Retriever
from .vault import (
    DuplicateQuestionError,
    SecretLikeContentError,
    capture_question,
    init_vault,
)


def _add_vault_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--vault", default="vault", help="path to the Obsidian vault (default: vault)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rag-obsidian",
        description="Learn from your own Teams answers stored in Obsidian.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init", help="create the vault layout")
    _add_vault_option(init_parser)

    capture_parser = subparsers.add_parser(
        "capture", help="store one curated Q&A note from an answer you gave"
    )
    _add_vault_option(capture_parser)
    capture_parser.add_argument("--question", required=True)
    capture_parser.add_argument("--answer", required=True)
    capture_parser.add_argument("--tag", action="append", dest="tags", default=[])
    capture_parser.add_argument("--source", default="teams")
    capture_parser.add_argument("--date", dest="created", default=None)
    capture_parser.add_argument("--force", action="store_true", help="allow near-duplicates")
    capture_parser.add_argument("--update", action="store_true", dest="update_existing",
                                help="update the existing note when a near-duplicate question exists")

    index_parser = subparsers.add_parser("index", help="rebuild the local index")
    _add_vault_option(index_parser)
    index_parser.add_argument("--index", default=None, help="index file path")

    search_parser = subparsers.add_parser("search", help="search the vault")
    _add_vault_option(search_parser)
    search_parser.add_argument("--index", default=None)
    search_parser.add_argument("--limit", type=int, default=5)
    search_parser.add_argument("query")

    ask_parser = subparsers.add_parser(
        "ask", help="answer only on high confidence, otherwise escalate"
    )
    _add_vault_option(ask_parser)
    ask_parser.add_argument("--index", default=None)
    ask_parser.add_argument("query")

    return parser


def _resolve_index(vault: Path, index_arg: str | None) -> Path:
    return Path(index_arg) if index_arg else default_index_path(vault)


def _ensure_index(vault: Path, index_arg: str | None) -> Path:
    index_path = _resolve_index(vault, index_arg)
    if not index_path.exists():
        return build_index(vault, index_path)
    return index_path


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = build_parser().parse_args(argv)
    vault = Path(args.vault)

    try:
        if args.command == "init":
            init_vault(vault)
            print(f"Bóveda lista: {vault}")
            return 0

        if args.command == "capture":
            path = capture_question(
                vault,
                question=args.question,
                answer=args.answer,
                tags=args.tags,
                source=args.source,
                created=args.created,
                force=args.force,
                update_existing=args.update_existing,
            )
            print(f"Guardado: {path}")
            return 0

        if args.command == "index":
            index_path = build_index(vault, _resolve_index(vault, args.index))
            loaded = load_index(index_path)
            print(f"Indexados {len(loaded.chunks)} fragmentos -> {index_path}")
            return 0

        if args.command == "search":
            index_path = _ensure_index(vault, args.index)
            retriever = Retriever(index_path)
            hits = retriever.search(args.query, limit=args.limit)
            if not hits:
                print("Sin notas coincidentes.")
                return 0
            for hit in hits:
                print(f"{hit.score:.3f}  {hit.chunk.path}  {hit.chunk.title}")
            return 0

        if args.command == "ask":
            index_path = _ensure_index(vault, args.index)
            retriever = Retriever(index_path)
            result = get_default_engine().answer(args.query, retriever)
            if result.should_answer:
                print(result.answer)
                if result.citations:
                    print("\nFuentes:")
                    for citation in result.citations:
                        print(f"- {citation}")
            else:
                print(f"ESCALAR: {result.escalation_reason}. Pregúntale a la persona experta.")
            return 0

    except (DuplicateQuestionError, SecretLikeContentError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except AnswerEngineError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
