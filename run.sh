#!/usr/bin/env bash
# =====================================================================
# run.sh - one-shot workflow: start SeekDB -> import -> test -> serve
#
# Usage:
#   bash run.sh                 start DB, import only if the table is empty,
#                               run tests, then start the web server
#   bash run.sh --quick         skip import (assume data already exists)
#   bash run.sh --reset         drop and re-import
#   bash run.sh --fake          import with fake embeddings (pipeline test only)
#   bash run.sh --no-serve      stop after tests
#   NO_SERVE=1 bash run.sh      same as --no-serve
#
# Environment:
#   BOOK_CSV       path to the books CSV
#   SEEKDB_HOME    SeekDB source/build directory (default: ../seekdb-fork)
#   PY             python executable (default: .venv/bin/python, else python3)
#   NO_SERVE=1     stop after tests
#   HF_ENDPOINT    HuggingFace endpoint (e.g. https://hf-mirror.com)
#
# Prerequisites:
#   pip install -r requirements.txt
#   SeekDB source must already be built (see README).
# =====================================================================
set -uo pipefail
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PY="${PY:-}"
if [[ -z $PY ]]; then
  if [[ -x "$PWD/.venv/bin/python" ]]; then
    PY="$PWD/.venv/bin/python"
  else
    PY="python3"
  fi
fi
BOOK_CSV="${BOOK_CSV:-$HOME/data/chinese_book_classification.csv}"
SEEKDB_HOME="${SEEKDB_HOME:-$(cd "$PWD/.." && pwd)/seekdb-fork}"
export SEEKDB_HOME
QUICK=0
FAKE=""
RESET=""
SERVE=1

usage() {
  cat <<'EOF'
Usage:
  bash run.sh                 start DB, import only if the table is empty,
                              run tests, then start the web server
  bash run.sh --quick         skip import (assume data already exists)
  bash run.sh --reset         drop and re-import
  bash run.sh --fake          import with fake embeddings (pipeline test only)
  bash run.sh --no-serve      stop after tests
  NO_SERVE=1 bash run.sh      same as --no-serve

Environment:
  BOOK_CSV       path to the books CSV
  SEEKDB_HOME    SeekDB source/build directory (default: ../seekdb-fork)
  PY             python executable (default: .venv/bin/python, else python3)
  NO_SERVE=1     stop after tests
  HF_ENDPOINT    HuggingFace endpoint (e.g. https://hf-mirror.com)
EOF
}

for a in "$@"; do
  case "$a" in
    --quick)    QUICK=1 ;;
    --fake)     FAKE="--fake-embed" ;;
    --reset)    RESET="--reset" ;;
    --no-serve) SERVE=0 ;;
    -h|--help)  usage; exit 0 ;;
    *) echo "[run] unknown option: $a (try --help)"; exit 2 ;;
  esac
done

if [[ "${NO_SERVE:-0}" == "1" ]]; then
  SERVE=0
fi

# Fake vectors and real vectors must never be mixed. Force a rebuild.
if [[ -n $FAKE && -z $RESET ]]; then
  echo "[run] --fake implies --reset (avoid mixing fake and real vectors)"
  RESET="--reset"
fi

step() { printf '\n=== %s ===\n' "$*"; }

# ---------------------------------------------------------------- 1 start DB
step "1/3 Start SeekDB"
echo "[run] SEEKDB_HOME=$SEEKDB_HOME"
bash ensure.sh || { echo "[run] failed to start SeekDB"; exit 3; }

# ---------------------------------------------------------------- 2 import
step "2/3 Import books"
if [[ $QUICK == 1 ]]; then
  echo "[run] --quick: skipping import"
else
  COUNT="$("$PY" - <<'PY' 2>/dev/null
import config, db
try:
    c = db.connect("admin", autocommit=True)
    with c.cursor() as cur:
        cur.execute("USE " + config.DB["database"])
        cur.execute("SELECT COUNT(*) AS n FROM books")
        print(cur.fetchone()["n"])
    c.close()
except Exception:
    print(0)
PY
)"
  COUNT="$(printf '%s' "${COUNT:-0}" | tail -n 1 | tr -dc '0-9')"
  COUNT="${COUNT:-0}"

  if [[ -z $RESET && $COUNT -gt 0 ]]; then
    echo "[run] books table already has $COUNT rows; skipping import (use --reset to rebuild)"
  else
    if [[ ! -f $BOOK_CSV ]]; then
      echo "[run] CSV not found: $BOOK_CSV"
      echo "      set BOOK_CSV=/path/to/file.csv"
      exit 5
    fi
    "$PY" init_db.py --csv "$BOOK_CSV" $FAKE $RESET || { echo "[run] import failed"; exit 6; }
  fi
fi

# ---------------------------------------------------------------- 3 test
step "3/3 Tests"
"$PY" -m pytest tests -v || echo "[run] some tests failed or were skipped; see output above"

if [[ $SERVE == 0 ]]; then
  echo "[run] --no-serve: done"
  exit 0
fi

echo
echo "Starting web server: http://127.0.0.1:8000  (Ctrl+C to stop)"
exec "$PY" app.py
