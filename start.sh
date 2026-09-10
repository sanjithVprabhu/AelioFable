#!/usr/bin/env bash
#
# Aelio — one command from a clean checkout to a console in your browser.
#
#   ./start.sh                 the shop-support demo, 120 sessions
#   ./start.sh 500             the same demo, more sessions
#   ./start.sh ./my-traces     your own folder of OTLP JSON exports
#
# The demo runs a support agent with two planted bugs — an "urgent" fast path
# that refunds before verifying eligibility, and an uncapped knowledge-base
# retry — first unobserved, then behind the gate. Aelio is told about neither.

set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"

VENV=".venv"
SPEC="demo/shop-constraints.yaml"
SPOOL="demo/shop_spool"
CONSOLE="demo/shop-console.html"
GATED_CONSOLE="demo/shop-console-gated.html"
SESSIONS=120
TRACES=""
FRESH=0
OPEN=1

die() { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }
say() { printf '\033[2m·\033[0m %s\n' "$*"; }

usage() {
  cat <<'USAGE'
Aelio — one command from a clean checkout to a console in your browser.

  ./start.sh                 the shop-support demo, 120 sessions
  ./start.sh 500             the same demo, more sessions
  ./start.sh ./my-traces     your own folder of OTLP JSON exports

Options:
  --spec FILE    constraints YAML to check the log against
                 (default: demo/shop-constraints.yaml)
  --out FILE     where to write the console
  --fresh        regenerate the demo traces and reinstall the package
  --no-open      write the console but do not open a browser
  -h, --help     this

The demo runs a support agent with two planted bugs — an "urgent" fast path
that refunds before verifying eligibility, and an uncapped knowledge-base
retry — first unobserved, then behind the gate. Aelio is told about neither;
it finds both and prices them.
USAGE
  exit 0
}

OUT=""
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help)  usage ;;
    --fresh)    FRESH=1; shift ;;
    --no-open)  OPEN=0; shift ;;
    --spec)     SPEC="${2:-}"; [ -n "$SPEC" ] || die "--spec needs a file"; shift 2 ;;
    --out)      OUT="${2:-}";  [ -n "$OUT" ]  || die "--out needs a file";  shift 2 ;;
    -*)         die "unknown option $1 (try --help)" ;;
    *)
      # One positional, two meanings: a session count for the demo, or a
      # folder of your own traces. They cannot be confused for each other.
      if [ -d "$1" ]; then TRACES="$1"
      elif printf '%s' "$1" | grep -qE '^[0-9]+$'; then SESSIONS="$1"
      else die "'$1' is neither a directory nor a session count"
      fi
      shift ;;
  esac
done

# ---------------------------------------------------------------- python

PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for c in python3.13 python3.12 python3.11 python3.10 python3; do
    command -v "$c" >/dev/null 2>&1 && { PY="$c"; break; }
  done
fi
[ -n "$PY" ] || die "no python3 on PATH. Aelio needs 3.10 or newer."

"$PY" - <<'CHECK' || die "python 3.10 or newer required (found $("$PY" -V 2>&1))"
import sys
raise SystemExit(0 if sys.version_info >= (3, 10) else 1)
CHECK

# An already-activated virtualenv is the one you meant to use; don't shadow it.
if [ -n "${VIRTUAL_ENV:-}" ]; then
  BIN="$VIRTUAL_ENV/bin"
  say "using the active virtualenv at $VIRTUAL_ENV"
else
  if [ "$FRESH" = 1 ] && [ -d "$VENV" ]; then say "removing $VENV"; rm -rf "$VENV"; fi
  if [ ! -d "$VENV" ]; then
    say "creating $VENV"
    "$PY" -m venv "$VENV" || die "could not create a virtualenv. On Debian/Ubuntu: apt install python3-venv"
  fi
  BIN="$VENV/bin"
fi
[ -x "$BIN/python" ] || die "no interpreter at $BIN/python"

# `import aelio` is not the test: the repo root is on sys.path, so the package
# imports fine with none of its dependencies present. The console script only
# exists once `pip install -e .` has run, and yaml only once deps are resolved.
# The demo drives a real pydantic-ai agent; analyzing your own traces does not.
TARGET="."
if [ -z "$TRACES" ]; then TARGET=".[demo]"; fi

need_install=0
[ -x "$BIN/aelio" ] || need_install=1
"$BIN/python" -c "import yaml" >/dev/null 2>&1 || need_install=1
if [ -z "$TRACES" ] && ! "$BIN/python" -c "import pydantic_ai" >/dev/null 2>&1; then
  need_install=1
fi

if [ "$need_install" = 1 ]; then
  say "installing aelio and its dependencies"
  "$BIN/python" -m pip install --quiet --upgrade pip >/dev/null 2>&1 || true
  "$BIN/python" -m pip install --quiet -e "$TARGET" || die "install failed"
fi

# ------------------------------------------------------------------ run

if [ -n "$TRACES" ]; then
  # Not inside the trace folder: the input directory stays exactly as you
  # gave it to us, and the next run does not have to skip its own output.
  OUT="${OUT:-$(basename "${TRACES%/}")-console.html}"
  ARGS=(analyze "$TRACES" --dashboard "$OUT")
  # Only pass a spec that exists: a missing one costs you the divergence
  # report, and saying so beats failing with an argparse error.
  if [ -f "$SPEC" ]; then ARGS+=(--spec "$SPEC")
  else say "no constraints file at $SPEC — running without a divergence report"
  fi
  if [ -f demo/targets.json ]; then ARGS+=(--targets demo/targets.json); fi
  say "analyzing $TRACES"
  "$BIN/python" -m aelio.cli "${ARGS[@]}" || die "analyze failed"
else
  if [ "$FRESH" = 1 ] || [ ! -d "$SPOOL" ]; then
    say "running the shop-support demo — $SESSIONS sessions, observed then gated"
    rm -rf "$SPOOL" demo/shop_spool_gated
    "$BIN/python" demo/run_shop.py "$SESSIONS" || die "the demo run failed"
  else
    say "reusing the traces in $SPOOL (--fresh to regenerate)"
    "$BIN/python" -m aelio.cli analyze "$SPOOL" \
      --spec "$SPEC" --targets demo/targets.json \
      --dashboard "${OUT:-$CONSOLE}" \
      --title "Aelio Console — shop-support-agent" \
      --subtitle "observe only · no enforcement" || die "analyze failed"
  fi
  OUT="${OUT:-$CONSOLE}"
fi

[ -f "$OUT" ] || die "no console was written to $OUT"

# ----------------------------------------------------------------- open

printf '\n\033[1mConsole:\033[0m %s\n' "$PWD/$OUT"
if [ -z "$TRACES" ] && [ "$OUT" = "$CONSOLE" ] && [ -f "$GATED_CONSOLE" ]; then
  printf '\033[1mGated:\033[0m   %s\n' "$PWD/$GATED_CONSOLE"
  printf '\033[2m          the same agent behind the gate — compare the two\033[0m\n'
fi

if [ "$OPEN" = 1 ]; then
  if command -v open >/dev/null 2>&1; then open "$OUT"
  elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$OUT" >/dev/null 2>&1 &
  else say "open it in a browser — this platform has no opener I recognise"
  fi
fi
