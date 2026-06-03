#!/usr/bin/env python3
"""A fake `claude` CLI for tests. Mimics the real headless output shapes
(captured from claude 2.1.159) for --output-format json and stream-json, so the
gateway's translation can be tested deterministically without using real quota.
"""

import json
import sys

USAGE = {
    "input_tokens": 1,
    "cache_creation_input_tokens": 0,
    "cache_read_input_tokens": 2055,
    "output_tokens": 4,
}
RESULT = {
    "type": "result", "subtype": "success", "is_error": False, "api_error_status": None,
    "result": "ok", "stop_reason": "end_turn", "session_id": "stub-session-1",
    "total_cost_usd": 0.0123, "usage": USAGE,
    "modelUsage": {"claude-opus-4-8[1m]": {"inputTokens": 1, "outputTokens": 4}},
}


def main() -> None:
    argv = sys.argv[1:]
    out_fmt = "text"
    if "--output-format" in argv:
        out_fmt = argv[argv.index("--output-format") + 1]
    try:
        sys.stdin.read()  # drain the prompt the gateway writes to stdin
    except Exception:
        pass

    if out_fmt == "stream-json":
        lines = [
            {"type": "system", "subtype": "init", "session_id": "stub-session-1"},
            {"type": "stream_event", "event": {"type": "message_start", "message": {
                "id": "msg_stub", "type": "message", "role": "assistant",
                "model": "claude-opus-4-8", "content": [], "stop_reason": None,
                "usage": {"input_tokens": 1, "cache_read_input_tokens": 2055,
                          "cache_creation_input_tokens": 0, "output_tokens": 0}}}},
            {"type": "stream_event", "event": {"type": "content_block_start", "index": 0,
                "content_block": {"type": "text", "text": ""}}},
            {"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                "delta": {"type": "text_delta", "text": "ok"}}},
            {"type": "assistant", "message": {"id": "msg_stub", "role": "assistant",
                "content": [{"type": "text", "text": "ok"}]}},
            {"type": "stream_event", "event": {"type": "content_block_stop", "index": 0}},
            {"type": "stream_event", "event": {"type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {"input_tokens": 1, "output_tokens": 4,
                          "cache_read_input_tokens": 2055, "cache_creation_input_tokens": 0}}},
            {"type": "stream_event", "event": {"type": "message_stop"}},
            RESULT,
        ]
        for obj in lines:
            sys.stdout.write(json.dumps(obj) + "\n")
            sys.stdout.flush()
    else:  # json (single result object)
        sys.stdout.write(json.dumps(RESULT) + "\n")


if __name__ == "__main__":
    main()
