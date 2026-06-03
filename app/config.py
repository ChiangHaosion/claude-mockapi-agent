"""Settings and the gateway-key registry.

This gateway's backend is the local `claude` CLI (Claude Code), which carries
its own subscription/OAuth auth. So gateway keys here are NOT upstream
credentials — they only gate access to the local gateway and label requests for
usage attribution. If keys.yaml has no entries, the gateway runs open (dev mode).
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field

import yaml


@dataclass(frozen=True)
class Principal:
    key: str
    name: str


def _as_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    claude_bin: str          # path to the claude CLI
    workdir: str             # cwd for the subprocess (isolated from local CLAUDE.md)
    model: str               # HARDCODED model passed to --model; empty = use the CLI's default
    disable_tools: bool      # run with --tools "" so Claude Code acts as a pure responder
    extra_args: tuple[str, ...]
    timeout_s: float
    admin_key: str | None
    keys_file: str
    db_path: str


def load_settings() -> Settings:
    workdir = os.environ.get("GATEWAY_WORKDIR") or os.path.join(
        tempfile.gettempdir(), "claude-gateway-workdir"
    )
    os.makedirs(workdir, exist_ok=True)
    extra = os.environ.get("GATEWAY_CLAUDE_EXTRA_ARGS", "").split()
    return Settings(
        claude_bin=os.environ.get("CLAUDE_BIN", "claude"),
        workdir=workdir,
        # The model is HARDCODED here, not taken from the request. Empty (default)
        # means "don't pass --model" → use the CLI's configured default. On
        # 1M-context accounts that's the only thing that works; explicit aliases
        # (opus/sonnet) can 400. Set GATEWAY_MODEL only if you've confirmed a
        # specific id resolves on your account.
        model=os.environ.get("GATEWAY_MODEL", "").strip(),
        disable_tools=_as_bool(os.environ.get("GATEWAY_DISABLE_TOOLS"), True),
        extra_args=tuple(extra),
        timeout_s=float(os.environ.get("GATEWAY_TIMEOUT_S", "600")),
        admin_key=os.environ.get("GATEWAY_ADMIN_KEY"),
        keys_file=os.environ.get("GATEWAY_KEYS_FILE", "./keys.yaml"),
        db_path=os.environ.get("GATEWAY_DB", "./gateway.db"),
    )


class KeyStore:
    """gateway key -> Principal (for access control + attribution).

    If empty, the gateway allows anonymous access (dev mode); callers are
    attributed to "anonymous".
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._by_key: dict[str, Principal] = {}
        self.reload()

    def reload(self) -> int:
        path = self._settings.keys_file
        by_key: dict[str, Principal] = {}
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            for entry in data.get("keys", []) or []:
                if not entry.get("enabled", True):
                    continue
                by_key[entry["key"]] = Principal(
                    key=entry["key"], name=entry.get("name", "unknown")
                )
        self._by_key = by_key
        return len(by_key)

    @property
    def require_auth(self) -> bool:
        return len(self._by_key) > 0

    def lookup(self, key: str | None) -> Principal | None:
        if not key:
            return None
        return self._by_key.get(key)

    def __len__(self) -> int:
        return len(self._by_key)
