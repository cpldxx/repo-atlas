"""Paths and settings. Everything can be overridden with environment variables."""
from __future__ import annotations

import ipaddress
import os
import re
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
WEB = PACKAGE / "web"
# Everything the app stores (maps, clones, settings) lives in one folder per user.
DATA = Path(os.environ.get("ATLAS_DATA", Path.home() / ".repo-atlas")).expanduser()
DB_PATH = DATA / "atlas.db"
REPOS = DATA / "repos"
SETTINGS_PATH = DATA / "config.json"

DEFAULT_PORT = int(os.environ.get("ATLAS_PORT", "47821"))


def _ollama_address(value: str) -> str:
    """Where to reach Ollama. A URL is used as written. A bare host is read the way Ollama reads OLLAMA_HOST: http,
    port 11434 unless one is given, and a listen-on-every-address host like 0.0.0.0 means this machine."""
    value = value.strip()
    if "://" in value:
        return value
    hostport, _, path = value.partition("/")
    try:   # a bare IP address; an IPv6 one has colons of its own and no port
        host, port = str(ipaddress.ip_address(hostport.strip("[]"))), None
    except ValueError:
        host, port = re.fullmatch(r"\[?(.*?)\]?(?::(\d*))?", hostport, re.S).groups()
    if host in ("", "0.0.0.0", "::"):
        host = "127.0.0.1"
    host = f"[{host}]" if ":" in host else host
    return f"http://{host}:{port or 11434}" + (f"/{path}" if path else "")


OLLAMA_URL = _ollama_address(os.environ.get("ATLAS_OLLAMA_URL") or os.environ.get("OLLAMA_HOST") or "")
# Empty means "pick the best installed model" (see llm.py).
CHAT_MODEL = os.environ.get("ATLAS_CHAT_MODEL", "")
EMBED_MODEL = os.environ.get("ATLAS_EMBED_MODEL", "nomic-embed-text-v2-moe")
CHAT_PREFERENCE = [
    "qwen3.6:35b",
    "qwen2.5-coder:32b",
    "qwen2.5:32b",
    "ministral-3:8b",
    "qwen2.5-coder:7b",
]

DEFAULT_LANG = os.environ.get("ATLAS_LANG", "en")
LEVEL_NAMES = {0: "symbol", 1: "file", 2: "module", 3: "component", 4: "area"}


def repo_paths(rid: str) -> tuple[Path, Path]:
    """(cloned source, Graphify output) for one repository."""
    base = REPOS / rid
    return base / "src", base / "graph"
