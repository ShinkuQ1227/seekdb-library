#!/usr/bin/env bash
# =====================================================================
# run.sh —— 一键复现：起库 → 建表导入 → 冒烟测试 → 起服务
#
# 用法：
#   bash run.sh                 完整流程（首次约几分钟，取决于数据量与模型下载）
#   bash run.sh --quick         库里已有数据时：跳过导入，只跑测试并起服务
#   bash run.sh --fake          用伪向量导数据，仅验证管线（结果不可写进报告）
#   bash run.sh --reset         删表重建后再导入
#   NO_SERVE=1 bash run.sh      跑完测试不起 web 服务（CI/取证用）
# =====================================================================
set -uo pipefail
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PY="${PY:-python3}"
BOOK_CSV="${BOOK_CSV:-$HOME/data/chinese_book_classification.csv}"
PORT="${PORT:-${SEEKDB_PORT:-2881}}"
QUICK=0; FAKE=""; RESET=""
for a in "$@"; do
  case "$a" in
    --quick) QUICK=1 ;;
    --fake)  FAKE="--fake-embed" ;;
    --reset) RESET="--reset" ;;
    *) echo "[run] 未知参数：$a（可用 --quick --fake --reset）"; exit 2 ;;
  esac
done

step() { printf '\n\033[1m=== %s ===\033[0m\n' "$*"; }

# ---------------------------------------------------------------- 1 起库
step "1/5 启动 SeekDB 实例"
bash ensure.sh || { echo "[run] 实例起不来，先按 ensure.sh 的提示处理"; exit 3; }

# ---------------------------------------------------------------- 2 依赖
step "2/5 Python 依赖"
if [[ "${SKIP_PIP:-0}" != "1" ]]; then
  "$PY" - <<'EOF' || pip install -r requirements.txt
import pymysql, fastapi, uvicorn, pytest            # noqa: F401
print("[run] 依赖已齐")
EOF
fi

# ---------------------------------------------------------------- 3 通路冒烟
step "3/5 PyMySQL + 向量通路（spike1）"
"$PY" spikes/spike1_pymysql.py || { echo "[run] spike1 失败，先修连接/向量语法，别急着导数据"; exit 4; }

# ---------------------------------------------------------------- 4 建库与数据
step "4/5 建表与导入"
BOOKS=$("$PY" - <<'EOF'
import db
try:
    c = db.connect("admin", autocommit=True)
    with c.cursor() as cur:
        try:
            cur.execute("USE " + __import__("config").DB["database"])
            cur.execute("SELECT COUNT(*) AS n FROM books")
            print(cur.fetchone()["n"])
        except Exception:
            print(0)
    c.close()
except Exception:
    print(0)
EOF
)
BOOKS=$(printf "%s" "$BOOKS" | tail -n 1 | tr -dc "0-9")
BOOKS="${BOOKS:-0}"
echo "[run] 当前 books 行数：${BOOKS:-0}"
if [[ $QUICK == 1 && ${BOOKS:-0} -gt 0 && -z $RESET ]]; then
  echo "[run] --quick：跳过导入"
elif [[ ${BOOKS:-0} -gt 0 && -z $RESET && $QUICK == 0 ]]; then
  echo "[run] 库里已有数据。要重建请加 --reset；只想跑测试用 --quick"
else
  if [[ ! -f $BOOK_CSV ]]; then
    echo "[run][ERROR] 找不到图书 CSV：$BOOK_CSV"
    echo "             设一下：BOOK_CSV=/path/to/csv bash run.sh"
    exit 5
  fi
  "$PY" init_db.py --csv "$BOOK_CSV" $FAKE $RESET || { echo "[run] 导入失败"; exit 6; }
fi

# ---------------------------------------------------------------- 5 测试 + 服务
step "5/5 测试（事务/并发/异常/索引）"
"$PY" -m pytest tests -v || echo "[run] 有用例失败或全部 skip，见上面的输出"

if [[ "${NO_SERVE:-0}" == "1" ]]; then
  echo "[run] NO_SERVE=1，不起服务。取证数据在 tests/out/ 与 spike 输出里。"
  exit 0
fi
echo
echo "启动 web 服务：http://127.0.0.1:8000  （Ctrl+C 停止）"
echo "另开一个终端跑 python demo.py 可以拿到报告用的三方检索对比数据。"
exec "$PY" app.py
