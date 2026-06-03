"""Translation between the Anthropic Messages API shape and the `claude` CLI.

Inbound  : a Messages API request (system + messages[]) -> a flat prompt string
           fed to `claude -p`, plus the system prompt for --system-prompt.
Outbound : the CLI `result` object -> an Anthropic Messages API response object.

Note: this bridges Claude Code as a *text responder*. The caller's `tools` are
not surfaced as tool_use blocks (Claude Code runs its own tools, which we
disable). Faithful tool_use round-trips would require an MCP-based mapping.
"""

from __future__ import annotations

import uuid


def _blocks_to_text(content) -> str:
    """Extract plain text from a message's content (string or block list)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            parts.append(block.get("text", ""))
        elif btype == "tool_result":
            inner = block.get("content")
            parts.append(f"[tool_result] {_blocks_to_text(inner)}")
        elif btype == "tool_use":
            parts.append(f"[tool_use {block.get('name','')}] {block.get('input', {})}")
        elif btype == "image":
            parts.append("[image omitted]")
    return "\n".join(p for p in parts if p)


def _stringify_system(system) -> str | None:
    if not system:
        return None
    if isinstance(system, str):
        return system
    # system can be a list of text blocks
    return "\n".join(
        b.get("text", "") for b in system if isinstance(b, dict) and b.get("type") == "text"
    ) or None


def messages_to_prompt(payload: dict) -> tuple[str, str | None]:
    """Return (prompt, system_text).

    Single user turn -> raw text. Multi-turn -> a labeled transcript (the API is
    stateless and the CLI runs with --no-session-persistence, so each call must
    carry its own context)."""
    system_text = _stringify_system(payload.get("system"))
    msgs = payload.get("messages", []) or []

    rendered = [(m.get("role", "user"), _blocks_to_text(m.get("content"))) for m in msgs]
    rendered = [(r, t) for r, t in rendered if t]

    if not rendered:
        return "", system_text
    if len(rendered) == 1:
        return rendered[0][1], system_text

    lines = []
    for role, text in rendered:
        label = "Human" if role == "user" else "Assistant"
        lines.append(f"{label}: {text}")
    return "\n\n".join(lines), system_text


def _clean_model(result: dict, requested_model: str) -> str:
    if requested_model:
        return requested_model
    model_usage = result.get("modelUsage") or {}
    if model_usage:
        # e.g. "claude-opus-4-8[1m]" -> "claude-opus-4-8"
        return next(iter(model_usage)).split("[", 1)[0]
    return "claude"


def map_usage(usage: dict) -> dict:
    return {
        "input_tokens": usage.get("input_tokens", 0) or 0,
        "output_tokens": usage.get("output_tokens", 0) or 0,
        "cache_read_input_tokens": usage.get("cache_read_input_tokens", 0) or 0,
        "cache_creation_input_tokens": usage.get("cache_creation_input_tokens", 0) or 0,
    }


def result_to_message(result: dict, requested_model: str) -> dict:
    """Build an Anthropic Messages API response from the CLI result object."""
    return {
        "id": "msg_" + uuid.uuid4().hex[:24],
        "type": "message",
        "role": "assistant",
        "model": _clean_model(result, requested_model),
        "content": [{"type": "text", "text": result.get("result", "")}],
        "stop_reason": result.get("stop_reason") or "end_turn",
        "stop_sequence": None,
        "usage": map_usage(result.get("usage") or {}),
    }
