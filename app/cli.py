"""Drives the local `claude` CLI in headless (-p) mode and exposes its output.

Two entry points:
  * run_json()   — `--output-format json`; returns the single `result` object.
  * run_stream() — `--output-format stream-json --include-partial-messages`;
                   async-yields ("event", <raw Anthropic stream event>) for each
                   embedded `stream_event`, plus a final ("result", <obj>).

The CLI's stream-json embeds byte-for-byte Anthropic streaming events under
`stream_event.event` (message_start / content_block_delta / ... / message_stop),
so streaming is a near-passthrough — see translate/main.
"""

from __future__ import annotations

import asyncio
import json
from typing import AsyncIterator

from .config import Settings


def build_args(settings: Settings, *, system: str | None, stream: bool) -> list[str]:
    args = [settings.claude_bin, "-p", "--no-session-persistence"]
    if stream:
        args += ["--output-format", "stream-json", "--include-partial-messages", "--verbose"]
    else:
        args += ["--output-format", "json"]
    if settings.disable_tools:
        args += ["--tools", ""]
    if settings.model:
        args += ["--model", settings.model]
    if system:
        # Replaces Claude Code's default agent system prompt, so with the
        # caller's own system prompt the CLI behaves like a vanilla responder.
        args += ["--system-prompt", system]
    args += list(settings.extra_args)
    return args


def _parse_result(stdout: bytes) -> dict | None:
    """Find the `result` JSON object in CLI stdout (json mode = one object)."""
    text = stdout.decode("utf-8", "replace").strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    # Fall back: scan lines for the result object.
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("type") == "result":
            return obj
    return None


async def run_json(settings: Settings, prompt: str, system: str | None) -> dict:
    """Run a non-streaming request. Returns the CLI `result` object, or a
    synthesized error-shaped result if the CLI produced no parseable output."""
    args = build_args(settings, system=system, stream=False)
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=settings.workdir,
    )
    try:
        stdout, stderr = await asyncio.wait_for(
            proc.communicate(prompt.encode("utf-8")), timeout=settings.timeout_s
        )
    except asyncio.TimeoutError:
        proc.kill()
        return _error_result(408, f"claude CLI timed out after {settings.timeout_s}s")

    result = _parse_result(stdout)
    if result is None:
        msg = stderr.decode("utf-8", "replace").strip() or "claude CLI produced no output"
        return _error_result(502, msg)
    return result


async def run_stream(
    settings: Settings, prompt: str, system: str | None
) -> AsyncIterator[tuple[str, dict]]:
    """Run a streaming request. Yields ("event", <anthropic stream event>) for
    each embedded stream event and ("result", <obj>) at the end."""
    args = build_args(settings, system=system, stream=True)
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,  # avoid pipe-buffer deadlock; errors surface in `result`
        cwd=settings.workdir,
    )
    assert proc.stdin and proc.stdout
    proc.stdin.write(prompt.encode("utf-8"))
    await proc.stdin.drain()
    proc.stdin.close()

    try:
        async for raw in proc.stdout:
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            etype = obj.get("type")
            if etype == "stream_event":
                event = obj.get("event")
                if isinstance(event, dict) and event.get("type"):
                    yield "event", event
            elif etype == "result":
                yield "result", obj
    finally:
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except asyncio.TimeoutError:
                proc.kill()


def _error_result(status: int, message: str) -> dict:
    return {
        "type": "result",
        "subtype": "error",
        "is_error": True,
        "api_error_status": status,
        "result": message,
        "stop_reason": "error",
        "usage": {},
        "total_cost_usd": 0,
        "modelUsage": {},
    }
