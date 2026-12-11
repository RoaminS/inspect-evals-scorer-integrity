#!/usr/bin/env bash
# One command, offline, 0 USD: regression checks on the real code in repos/,
# defensive controller, witnesses and mutants. Writes results/latest_summary.json.
#   AUDIT_DIR  directory holding repos/inspect_ai and repos/inspect_evals (default: parent of this script)
#   PY         python with inspect_ai's dependencies and pytest
#              (default: $AUDIT_DIR/venv_lot2b/bin/python if present, else python3)
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
AUDIT="${AUDIT_DIR:-$(cd "$HERE/.." && pwd)}"
if [ -z "${PY:-}" ]; then
  if [ -x "$AUDIT/venv_lot2b/bin/python" ]; then PY="$AUDIT/venv_lot2b/bin/python"; else PY="$(command -v python3 || true)"; fi
fi

[ -x "$PY" ] || { echo "python not found: $PY (set PY=...)" >&2; exit 2; }
for repo in inspect_ai inspect_evals; do
  [ -d "$AUDIT/repos/$repo/src" ] || { echo "missing $AUDIT/repos/$repo (set AUDIT_DIR=...)" >&2; exit 2; }
done

export AUDIT_DIR="$AUDIT"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$AUDIT/repos/inspect_ai/src:$AUDIT/repos/inspect_evals/src:$HERE"
export INSPECT_LOG_DIR="$(mktemp -d)"
trap 'rm -rf "$INSPECT_LOG_DIR"' EXIT
cd "$HERE"

SECONDS=0
"$PY" -m pytest -q -p no:cacheprovider tests
"$PY" run_all.py
"$PY" make_manifest.py   # SHOWCASE_MANIFEST.json is derived from results/latest_summary.json
echo "reproduce.sh total: ${SECONDS}s"
