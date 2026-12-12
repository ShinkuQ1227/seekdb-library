#!/usr/bin/env bash
# =====================================================================
# ensure.sh - idempotent SeekDB instance startup (WSL2 / Ubuntu 22.04)
#
# Handles the common leftover-pid failure:
#   [sdb][ERROR] managed seekdb process is unavailable:
#                seekdb pid=12345 is not running
# Cause: a stale build/dev-instance/run/seekdb.pid after an unclean exit,
#        or another observer process holding port 2881 / the data directory.
# Fix: remove only the stale pid file and dead processes. Never delete the
#      run/ data directory.
#
# Usage:  bash ensure.sh
# Options:
#   SEEKDB_HOME=~/seekdb-fork   SeekDB source directory (default: ~/seekdb-fork)
#   STOP_FIRST=1                stop leftover observer processes first
#   PORT=2881                   port to wait for
# =====================================================================
set -uo pipefail

SEEKDB_HOME="${SEEKDB_HOME:-$HOME/seekdb-fork}"
PORT="${PORT:-${SEEKDB_PORT:-2881}}"
RUN_DIR="$SEEKDB_HOME/build/dev-instance/run"
PID_FILE="$RUN_DIR/seekdb.pid"
WAIT_SECS="${WAIT_SECS:-150}"

info() { printf '[ensure] %s\n' "$*"; }
warn() { printf '[ensure][WARN] %s\n' "$*" >&2; }

port_open() {   # plain bash port probe; no nc/ss dependency
  (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null
}

alive() { [[ -n "${1:-}" ]] && kill -0 "$1" 2>/dev/null; }

wait_port() {
  local i=0
  while (( i < WAIT_SECS )); do
    if port_open; then info "port $PORT is ready (waited ${i}s)"; return 0; fi
    sleep 1; ((i++))
  done
  return 1
}

# ---------------------------------------------------------------- 0 already running?
if port_open; then
  info "SeekDB is already listening on $PORT; nothing to do."
  exit 0
fi

if [[ ! -d $SEEKDB_HOME ]]; then
  warn "SeekDB source directory not found: $SEEKDB_HOME"
  warn "Set SEEKDB_HOME=... if it lives elsewhere."
  warn "If it is not built yet: cd seekdb-fork && ./build.sh"
  exit 2
fi

# ---------------------------------------------------------------- 1 stale pid
if [[ -f $PID_FILE ]]; then
  pid="$(tr -dc '0-9' < "$PID_FILE")"
  if alive "$pid"; then
    info "pid=$pid is still alive but $PORT is not listening; waiting for startup."
    if wait_port; then exit 0; fi
    warn "still not listening after ${WAIT_SECS}s; check logs under: $RUN_DIR"
  else
    info "pid=$pid is gone; removing the stale pid file (data directory is untouched)."
    rm -f "$PID_FILE"
  fi
fi

# ---------------------------------------------------------------- 2 stray observers
others="$(pgrep -f 'observer' 2>/dev/null | tr '\n' ' ')"
if [[ -n ${others// /} ]]; then
  warn "observer processes not tracked by the pid file: $others"
  if [[ "${STOP_FIRST:-0}" == "1" ]]; then
    info "STOP_FIRST=1: killing them one by one."
    # shellcheck disable=SC2086
    kill $others 2>/dev/null
    sleep 3
    alive_pids="$(pgrep -f 'observer' 2>/dev/null | tr '\n' ' ')"
    [[ -n ${alive_pids// /} ]] && { warn "still running: $alive_pids; confirm and use kill -9"; }
  else
    warn "If they conflict with this start: cd $SEEKDB_HOME && ./stop.sh"
    warn "or run: STOP_FIRST=1 bash ensure.sh"
  fi
fi

# ---------------------------------------------------------------- 3 start
info "Running $SEEKDB_HOME/start.sh ..."
if ! (cd "$SEEKDB_HOME" && ./start.sh); then
  warn "./start.sh returned non-zero. If it reports 'managed seekdb process is unavailable':"
  warn "  1) cd $SEEKDB_HOME && ./stop.sh"
  warn "  2) rm -f $PID_FILE"
  warn "  3) bash ensure.sh"
  exit 3
fi
if wait_port; then
  info "Done. Next: python spikes/spike1_pymysql.py to verify the PyMySQL path."
  exit 0
fi
warn "start command ran but $PORT is still not listening."
warn "Please inspect the newest log under: $RUN_DIR"
exit 4
