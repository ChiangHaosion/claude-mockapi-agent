#!/usr/bin/env bash
# Run the Claude CLI Gateway as a background process.
#
#   ./run.sh [start]   start in the background (default)
#   ./run.sh stop      stop the running gateway
#   ./run.sh restart   stop then start
#   ./run.sh status    report whether it's running
#   ./run.sh logs [N]  tail -f the last N (default 40) log lines
#
# Honors HOST/PORT (default 0.0.0.0:8080), loads ./.env, and forwards any extra
# args after `start` to uvicorn, e.g. ./run.sh start --reload
set -euo pipefail

# Operate from the project root no matter where the script is invoked from.
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PID_FILE="${GATEWAY_PID_FILE:-gateway.pid}"
LOG_FILE="${GATEWAY_LOG_FILE:-gateway.log}"

is_running() {
  [[ -f "$PID_FILE" ]] || return 1
  local pid; pid="$(cat "$PID_FILE" 2>/dev/null || true)"
  [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null
}

cmd_start() {
  if is_running; then
    echo "[run] already running (pid $(cat "$PID_FILE")) — use ./run.sh restart"
    return 0
  fi
  rm -f "$PID_FILE"  # drop any stale pid file from a previous crash

  # Load .env exactly as the README documents: auto-export every assignment.
  if [[ -f .env ]]; then
    set -a
    # shellcheck disable=SC1091
    . ./.env
    set +a
    echo "[run] loaded .env"
  fi

  local host="${HOST:-0.0.0.0}"
  local port="${PORT:-8080}"
  local claude_bin="${CLAUDE_BIN:-claude}"

  # Soft checks — warn but don't abort (CLAUDE_BIN may be a stub; deps may live
  # in an already-active venv).
  if ! command -v "$claude_bin" >/dev/null 2>&1; then
    echo "[run] WARNING: claude CLI '$claude_bin' not found on PATH — set CLAUDE_BIN" >&2
  fi
  if [[ -n "${ANTHROPIC_API_KEY:-}" ]]; then
    echo "[run] WARNING: ANTHROPIC_API_KEY is set — the CLI may bill the per-token API" >&2
    echo "[run]          instead of your subscription. Unset it for subscription billing." >&2
  fi

  # Prefer the uvicorn entrypoint; fall back to the module form if it's absent.
  local launcher
  if command -v uvicorn >/dev/null 2>&1; then
    launcher=(uvicorn)
  else
    launcher=(python3 -m uvicorn)
  fi

  echo "[run] starting gateway on http://$host:$port (log: $LOG_FILE)"
  # nohup + redirect so it survives this shell; capture stdout (JSON usage logs)
  # and stderr (uvicorn) into one log file.
  nohup "${launcher[@]}" app.main:app --host "$host" --port "$port" "$@" \
    >>"$LOG_FILE" 2>&1 &
  local pid=$!
  echo "$pid" >"$PID_FILE"
  disown "$pid" 2>/dev/null || true

  # Give it a moment, then confirm it didn't die immediately (e.g. port in use).
  sleep 1
  if is_running; then
    echo "[run] started (pid $pid)"
  else
    echo "[run] FAILED to start — last log lines:" >&2
    tail -n 15 "$LOG_FILE" >&2 2>/dev/null || true
    rm -f "$PID_FILE"
    return 1
  fi
}

cmd_stop() {
  if ! is_running; then
    echo "[run] not running"
    rm -f "$PID_FILE"
    return 0
  fi
  local pid; pid="$(cat "$PID_FILE")"
  echo "[run] stopping (pid $pid)"
  kill "$pid" 2>/dev/null || true
  # Wait up to ~10s for a graceful shutdown, then force it.
  for _ in $(seq 1 50); do
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.2
  done
  if kill -0 "$pid" 2>/dev/null; then
    echo "[run] forcing kill" >&2
    kill -9 "$pid" 2>/dev/null || true
  fi
  rm -f "$PID_FILE"
  echo "[run] stopped"
}

cmd_status() {
  if is_running; then
    echo "[run] running (pid $(cat "$PID_FILE"))"
  else
    echo "[run] not running"
    return 1
  fi
}

cmd_logs() {
  [[ -f "$LOG_FILE" ]] || { echo "[run] no log file yet ($LOG_FILE)" >&2; return 1; }
  exec tail -n "${1:-40}" -f "$LOG_FILE"
}

action="${1:-start}"
if [[ $# -gt 0 ]]; then shift; fi
case "$action" in
  start)   cmd_start "$@" ;;
  stop)    cmd_stop ;;
  restart) cmd_stop; cmd_start "$@" ;;
  status)  cmd_status ;;
  logs)    cmd_logs "$@" ;;
  *) echo "usage: ./run.sh [start|stop|restart|status|logs]" >&2; exit 2 ;;
esac
