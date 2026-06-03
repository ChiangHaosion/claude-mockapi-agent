# Claude CLI Gateway

Wraps the local **`claude` CLI** (Claude Code) and exposes an **Anthropic
Messages API** endpoint (`POST /v1/messages`). Agents that speak the Anthropic
API — point them at this gateway and they run on your **Claude Code
subscription** instead of the per-token API.

```
agent ──POST /v1/messages (Anthropic shape)──▶  gateway  ──spawn──▶  claude -p ...
  (x-api-key: gw-...)                             │  request → prompt + flags
                                                  │  CLI output → Anthropic shape
                                                  └─ usage/cost log (CLI-reported)
```

The CLI's `stream-json` output embeds byte-for-byte Anthropic streaming events,
so **streaming is a near-passthrough** — the official Anthropic SDK parses the
gateway's SSE stream unchanged.

## Layout

| File | Purpose |
|---|---|
| `app/main.py` | FastAPI app: routes, auth, SSE re-framing, usage logging |
| `app/cli.py` | Drives `claude -p` (json + stream-json) via asyncio subprocess |
| `app/translate.py` | Messages API ⟷ CLI translation (prompt build, response build) |
| `app/config.py` | Settings + gateway-key registry |
| `app/observability.py` | stdout JSON log + SQLite usage/cost + aggregation |
| `keys.example.yaml` | Gateway key registry (copy to `keys.yaml`) |

## Prerequisites

- `claude` CLI installed and **logged in** (`claude` once interactively, or
  `claude setup-token`). The gateway uses the CLI's own auth.
- Python 3.10+.

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env            # review CLI/backend settings
cp keys.example.yaml keys.yaml  # optional: gateway keys (omit = open/dev mode)

./run.sh                        # loads .env, then launches uvicorn on 0.0.0.0:8080
```

`run.sh` honors `HOST`/`PORT` and forwards extra args to uvicorn, e.g.
`HOST=127.0.0.1 PORT=9000 ./run.sh` or `./run.sh --reload` for dev. It warns if
`ANTHROPIC_API_KEY` is set (which can divert billing to the per-token API).

> To bill your **subscription**, ensure `ANTHROPIC_API_KEY` is **not** set in the
> gateway's environment — with it set, the CLI may use per-token API billing.

## Point an agent at it

The agent keeps using the Anthropic SDK and just changes `base_url` + uses a
**gateway** key.

**Python SDK**
```python
import anthropic

client = anthropic.Anthropic(
    base_url="http://localhost:8080",   # the gateway
    api_key="gw-openclaw-7f3c9b2e",      # a gateway key (or any string in dev mode)
)
resp = client.messages.create(
    model="claude-opus-4-8",             # see "Model handling" below
    max_tokens=1024,
    messages=[{"role": "user", "content": "Reply with exactly: ok"}],
)
print(resp.content[0].text)
```

**Env (zero code change for SDK-based agents)**
```bash
export ANTHROPIC_BASE_URL=http://localhost:8080
export ANTHROPIC_API_KEY=gw-openclaw-7f3c9b2e
```

**curl (streaming)**
```bash
curl http://localhost:8080/v1/messages \
  -H "content-type: application/json" \
  -H "x-api-key: gw-openclaw-7f3c9b2e" \
  -d '{"model":"claude-opus-4-8","max_tokens":256,"stream":true,
       "messages":[{"role":"user","content":"Write a haiku"}]}'
```

## Endpoints

| Method | Path | Notes |
|---|---|---|
| `POST` | `/v1/messages` | Anthropic-shaped; non-streaming JSON or SSE stream |
| `GET`  | `/healthz` | Backend + auth status |
| `GET`  | `/admin/usage` | Per-agent usage/cost (needs `x-admin-key`) |
| `POST` | `/admin/reload` | Hot-reload `keys.yaml` (needs `x-admin-key`) |

## Model handling

By default the gateway does **not** forward the request's `model` to the CLI —
it uses the CLI's configured default. On accounts set up for 1M context, passing
explicit aliases (`opus`, `sonnet`) can return `400 enable 1m context`, while the
default works. Set `GATEWAY_PASS_MODEL=true` only after confirming your aliases
resolve. The agent's `model` field is still echoed back in the response.

## Known limitations

- **No tool_use passthrough.** This bridges Claude Code as a *text responder*:
  `system` + `messages` go in, assistant text comes out. The caller's `tools`
  are not surfaced as `tool_use` blocks (Claude Code runs its own tools, which
  we disable via `--tools ""`). If your agent needs to drive tools itself, that
  requires an MCP-based mapping — not built here.
- `max_tokens`, `temperature`, `stop_sequences` from the request are not
  enforced (the CLI has no equivalent flags).
- Multi-turn `messages` are flattened into a transcript prompt (the CLI runs
  with `--no-session-persistence`). Single-user-turn requests pass through
  verbatim.

## Notes

- Usage and **cost come from the CLI itself** (`total_cost_usd`, `usage`) — no
  estimation needed. Logged per request to stdout (JSON) and SQLite.
- Possible next steps: per-agent rate limiting/budgets, session mapping (reuse a
  `claude` session via `--resume` for cheaper multi-turn), or MCP-based tool_use.
