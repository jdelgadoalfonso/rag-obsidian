"""Minimal .env loader (no external dependencies).

Reads KEY=value lines from a .env file into os.environ without overriding
variables already set in the real shell environment. Supports comments,
`export KEY=` prefixes, and single/double-quoted values. Malformed lines
are ignored. The .env file itself is gitignored in this repo; never commit
it or share it — it may contain API tokens.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _parse_value(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] in {"'", '"'}:
        closing = value.find(value[0], 1)
        if closing > 0:
            return value[1:closing]
    # Unquoted values: strip an inline comment dangling after whitespace.
    if " #" in value:
        value = value.split(" #", 1)[0].rstrip()
    return value


def load_dotenv(path: str | Path = ".env", override: bool = False) -> dict[str, str]:
    """Load KEY=value pairs from path into os.environ.

    Existing shell variables win unless override=True. Returns the parsed
    pairs (empty dict when the file does not exist).
    """
    dotenv_path = Path(path)
    if not dotenv_path.is_file():
        return {}

    loaded: dict[str, str] = {}
    for line in dotenv_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export "):].lstrip()
        if "=" not in stripped:
            continue
        key, raw_value = stripped.split("=", 1)
        key = key.strip()
        if not _KEY_RE.match(key):
            continue
        value = _parse_value(raw_value)
        loaded[key] = value
        if override or key not in os.environ:
            os.environ[key] = value
    return loaded
