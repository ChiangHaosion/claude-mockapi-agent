"""Claude Gateway — exposes the local `claude` CLI behind an Anthropic Messages
API endpoint, so agents (openclaw-style) can call it as if it were
api.anthropic.com while it actually runs on your Claude Code subscription.

  agent ──POST /v1/messages (Anthropic shape)──▶ gateway ──spawn──▶ `claude -p`
                                                   │ translate req → prompt/flags
                                                   │ translate CLI output → Anthropic
                                                   └─ usage/cost log (CLI-reported)

Run:  uvicorn app.main:app --host 0.0.0.0 --port 8080
"""

from __future__ import annotations

import json
import time
import uuid
from typing import AsyncIterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from . import cli, translate
from .config import KeyStore, Principal, Settings, load_settings
from .observability import Observer, UsageRecord

settings: Settings = load_settings()
keystore: KeyStore = KeyStore(settings)
observer: Observer = Observer(settings.db_path)

app = FastAPI(title="Claude CLI Gateway")

_ERROR_TYPES = {
    400: "invalid_request_error",
    401: "authentication_error",
    403: "permission_error",
    404: "not_found_error",
    408: "timeout_error",
    429: "rate_limit_error",
}


def _anthropic_error(status: int, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={
            "type": "error",
            "error": {"type": _ERROR_TYPES.get(status, "api_error"), "message": message},
        },
    )


@app.exception_handler(HTTPException)
async def _http_exc_handler(request: Request, exc: HTTPException):
    return _anthropic_error(exc.status_code, str(exc.detail))


def authenticate(request: Request) -> Principal:
    if not keystore.require_auth:
        return Principal(key="", name="anonymous")  # dev mode: no keys configured
    key = request.headers.get("x-api-key")
    if not key:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            key = auth[7:].strip()
    principal = keystore.lookup(key)
    if principal is None:
        raise HTTPException(status_code=401, detail="invalid or missing gateway API key")
    return principal


def _require_admin(request: Request) -> None:
    if not settings.admin_key or request.headers.get("x-admin-key") != settings.admin_key:
        raise HTTPException(status_code=401, detail="admin authentication required")


@app.get("/healthz")
async def healthz():
    return {
        "status": "ok",
        "backend": "claude-cli",
        "claude_bin": settings.claude_bin,
        "auth_required": keystore.require_auth,
        "keys_loaded": len(keystore),
    }


@app.get("/admin/usage")
async def admin_usage(request: Request):
    _require_admin(request)
    return {"agents": observer.usage_summary()}


@app.post("/admin/reload")
async def admin_reload(request: Request):
    _require_admin(request)
    return {"status": "reloaded", "keys_loaded": keystore.reload()}


@app.post("/v1/messages")
async def messages(request: Request):
    principal = authenticate(request)
    body = await request.body()
    try:
        payload = json.loads(body) if body else {}
    except json.JSONDecodeError:
        return _anthropic_error(400, "request body is not valid JSON")

    prompt, system = translate.messages_to_prompt(payload)
    if not prompt and not system:
        return _anthropic_error(400, "request has no messages content to forward")
    # The request's `model` is ignored — the gateway uses a hardcoded model
    # (settings.model, or the CLI default when empty). settings.model is what we
    # report back in the response.
    is_stream = bool(payload.get("stream", False))
    t0 = time.monotonic()

    if not is_stream:
        result = await cli.run_json(settings, prompt, system)
        latency_ms = int((time.monotonic() - t0) * 1000)
        status = 200 if not result.get("is_error") else int(result.get("api_error_status") or 502)
        _record(result, principal.name, settings.model, stream=False, status=status, latency_ms=latency_ms)
        if result.get("is_error"):
            return _anthropic_error(status, result.get("result", "claude CLI error"))
        return JSONResponse(content=translate.result_to_message(result, settings.model))

    return StreamingResponse(
        _sse(prompt, system, principal.name, t0),
        media_type="text/event-stream",
        headers={"cache-control": "no-cache"},
    )


async def _sse(prompt: str, system: str | None, agent: str, t0: float) -> AsyncIterator[bytes]:
    """Re-frame the CLI's embedded stream events as Anthropic SSE, and record
    usage from the terminal `result` event."""
    saw_event = False
    async for kind, obj in cli.run_stream(settings, prompt, system):
        if kind == "event":
            saw_event = True
            yield _sse_frame(obj["type"], obj)
        elif kind == "result":
            latency_ms = int((time.monotonic() - t0) * 1000)
            status = 200 if not obj.get("is_error") else int(obj.get("api_error_status") or 502)
            _record(obj, agent, settings.model, stream=True, status=status, latency_ms=latency_ms)
            if obj.get("is_error") and not saw_event:
                # Surface CLI/API errors that aborted before any stream event.
                yield _sse_frame("error", {
                    "type": "error",
                    "error": {"type": _ERROR_TYPES.get(status, "api_error"),
                              "message": obj.get("result", "claude CLI error")},
                })


def _sse_frame(event_type: str, data: dict) -> bytes:
    return f"event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")


def _record(result: dict, agent: str, requested_model: str, *, stream: bool, status: int, latency_ms: int) -> None:
    usage = result.get("usage") or {}
    model = translate._clean_model(result, requested_model)
    observer.record(
        UsageRecord(
            ts=time.time(),
            request_id=result.get("session_id"),
            agent=agent,
            model=model,
            stream=stream,
            status=status,
            latency_ms=latency_ms,
            input_tokens=usage.get("input_tokens", 0) or 0,
            output_tokens=usage.get("output_tokens", 0) or 0,
            cache_read_tokens=usage.get("cache_read_input_tokens", 0) or 0,
            cache_creation_tokens=usage.get("cache_creation_input_tokens", 0) or 0,
            # Prefer the CLI's own cost (accurate for subscription billing).
            cost_usd=result.get("total_cost_usd"),
        )
    )
