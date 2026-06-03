"""Smoke test against a STUB claude CLI (fake_claude.py) — no real quota used.

Validates: health, auth, non-streaming Messages translation, streaming SSE
re-framing, and usage/cost recording.
"""

import os
import stat
import tempfile

_tmp = tempfile.mkdtemp()
KEYS = os.path.join(_tmp, "keys.yaml")
with open(KEYS, "w") as f:
    f.write('keys:\n  - key: "gw-test"\n    name: "test-agent"\n    enabled: true\n')

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_claude.py")
os.chmod(FAKE, os.stat(FAKE).st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)

os.environ["CLAUDE_BIN"] = FAKE
os.environ["GATEWAY_KEYS_FILE"] = KEYS
os.environ["GATEWAY_DB"] = os.path.join(_tmp, "gateway.db")
os.environ["GATEWAY_ADMIN_KEY"] = "admin-secret"
os.environ["GATEWAY_WORKDIR"] = _tmp
os.environ.pop("ANTHROPIC_API_KEY", None)

from fastapi.testclient import TestClient

from app import main

AUTH = {"x-api-key": "gw-test"}


def run():
    with TestClient(main.app) as client:
        # 1. health
        r = client.get("/healthz")
        assert r.status_code == 200, r.text
        assert r.json()["backend"] == "claude-cli" and r.json()["auth_required"] is True
        print("[ok] /healthz ->", r.json())

        # 2. auth rejection
        r = client.post("/v1/messages",
                        json={"model": "claude-opus-4-8", "max_tokens": 8,
                              "messages": [{"role": "user", "content": "hi"}]},
                        headers={"x-api-key": "WRONG"})
        assert r.status_code == 401 and r.json()["error"]["type"] == "authentication_error", r.text
        print("[ok] bad key -> 401")

        # 3. non-streaming: Anthropic message shape + usage
        r = client.post("/v1/messages",
                        json={"model": "claude-opus-4-8", "max_tokens": 8,
                              "messages": [{"role": "user", "content": "Reply with exactly: ok"}]},
                        headers=AUTH)
        assert r.status_code == 200, r.text
        msg = r.json()
        assert msg["type"] == "message" and msg["role"] == "assistant", msg
        assert msg["content"][0]["text"] == "ok", msg
        assert msg["model"] == "claude-opus-4-8", msg
        assert msg["stop_reason"] == "end_turn", msg
        assert msg["usage"]["output_tokens"] == 4, msg
        assert msg["usage"]["cache_read_input_tokens"] == 2055, msg
        print("[ok] non-stream ->", {"text": msg["content"][0]["text"], "usage": msg["usage"]})

        # 4. streaming: re-framed Anthropic SSE
        with client.stream("POST", "/v1/messages",
                           json={"model": "claude-opus-4-8", "max_tokens": 8, "stream": True,
                                 "messages": [{"role": "user", "content": "stream please"}]},
                           headers=AUTH) as sr:
            assert sr.status_code == 200, sr.status_code
            assert "text/event-stream" in sr.headers.get("content-type", "")
            body = "".join(sr.iter_text())
        for needle in ("event: message_start", "event: content_block_delta",
                       '"text_delta"', '"text": "ok"', "event: message_delta", "event: message_stop"):
            assert needle in body, f"missing {needle!r} in SSE:\n{body}"
        print("[ok] stream SSE re-framed (message_start..message_stop, delta 'ok')")

        # 5. usage aggregation (2 recorded calls for test-agent)
        r = client.get("/admin/usage", headers={"x-admin-key": "admin-secret"})
        assert r.status_code == 200, r.text
        row = {a["agent"]: a for a in r.json()["agents"]}["test-agent"]
        assert row["requests"] == 2, row
        assert row["output_tokens"] == 8, row          # 4 + 4
        assert row["cost_usd"] == round(0.0123 * 2, 4), row
        print("[ok] /admin/usage ->", row)

    print("\nALL SMOKE TESTS PASSED")


if __name__ == "__main__":
    run()
