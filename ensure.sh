#!/usr/bin/env bash
# =====================================================================
# ensure.sh —— 幂等启动 SeekDB 实例（WSL2 / Ubuntu 22.04）
#
# 专治中期报告里踩过的坑：
#   [sdb][ERROR] managed seekdb process is unavailable:
#                seekdb pid=12345 is not running
#   原因：上一次异常退出后 build/dev-instance/run/seekdb.pid 残留，
#        或本机另有 observer 进程占着 2881/数据目录。
#   处理：只清 pid 标志文件与确认已死的进程，绝不动 run/ 下的数据目录。
#
# 用法：  bash ensure.sh
# 可选：  SEEKDB_HOME=~/seekdb-fork  STOP_FIRST=1(先停掉遗留 observer)  PORT=2881
# =====================================================================
set -uo pipefail

SEEKDB_HOME="${SEEKDB_HOME:-$HOME/seekdb-fork}"
PORT="${PORT:-${SEEKDB_PORT:-2881}}"
RUN_DIR="$SEEKDB_HOME/build/dev-instance/run"
PID_FILE="$RUN_DIR/seekdb.pid"
WAIT_SECS="${WAIT_SECS:-150}"

info() { printf '[ensure] %s\n' "$*"; }
warn() { printf '[ensure][WARN] %s\n' "$*" >&2; }

port_open() {   # 纯 bash 探端口，不依赖 nc / ss
  (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null
}

alive() { [[ -n "${1:-}" ]] && kill -0 "$1" 2>/dev/null; }

wait_port() {
  local i=0
  while (( i < WAIT_SECS )); do
    if port_open; then info "$PORT 端口已就绪（等了 ${i}s）"; return 0; fi
    sleep 1; ((i++))
  done
  return 1
}

# ---------------------------------------------------------------- 0 已在跑？
if port_open; then
  info "SeekDB 已在 $PORT 上监听，无需操作。"
  exit 0
fi

if [[ ! -d $SEEKDB_HOME ]]; then
  warn "找不到源码目录 $SEEKDB_HOME（可用 SEEKDB_HOME=... 指定）。"
  warn "若还没编译：cd seekdb-fork && ./build.sh"
  exit 2
fi

# ---------------------------------------------------------------- 1 pid 残留
if [[ -f $PID_FILE ]]; then
  pid="$(tr -dc '0-9' < "$PID_FILE")"
  if alive "$pid"; then
    info "pid=$pid 进程仍在，但 $PORT 未监听 —— 可能还在启动中，先等它。"
    if wait_port; then exit 0; fi
    warn "等了 ${WAIT_SECS}s 仍未监听。手工看日志：$RUN_DIR 下的 *.log"
  else
    info "pid=$pid 已不存在，清理残留标志文件（只删这个文件，不碰数据目录）。"
    rm -f "$PID_FILE"
  fi
fi

# ---------------------------------------------------------------- 2 别的 observer 占坑
others="$(pgrep -f 'observer' 2>/dev/null | tr '\n' ' ')"
if [[ -n ${others// /} ]]; then
  warn "发现未被 pid 文件跟踪的 observer 进程：$others"
  if [[ "${STOP_FIRST:-0}" == "1" ]]; then
    info "STOP_FIRST=1，逐个 kill。"
    # shellcheck disable=SC2086
    kill $others 2>/dev/null
    sleep 3
    alive_pids="$(pgrep -f 'observer' 2>/dev/null | tr '\n' ' ')"
    [[ -n ${alive_pids// /} ]] && { warn "还在：$alive_pids —— 请手工确认后 kill -9"; }
  else
    warn "如与本次启动冲突：cd $SEEKDB_HOME && ./stop.sh，或 STOP_FIRST=1 bash ensure.sh"
  fi
fi

# ---------------------------------------------------------------- 3 启动
info "执行 $SEEKDB_HOME/start.sh ..."
if ! (cd "$SEEKDB_HOME" && ./start.sh); then
  warn "./start.sh 返回非 0。若报 'managed seekdb process is unavailable'："
  warn "  1) cd $SEEKDB_HOME && ./stop.sh"
  warn "  2) rm -f $PID_FILE"
  warn "  3) bash ensure.sh"
  exit 3
fi
if wait_port; then
  info "完成。现在可以跑 python spikes/spike1_pymysql.py 验证 PyMySQL 通路。"
  exit 0
fi
warn "启动命令已执行但 $PORT 未监听，请把 $RUN_DIR 下最新日志贴出来定位。"
exit 4
