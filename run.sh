#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="$DIR/.venv"

# Recreate venv automatically if missing or if its pip wrapper points to an old moved path.
if [ ! -x "$VENV/bin/python3" ] || ! "$VENV/bin/python3" -c "import textual, docx, yaml, jinja2, click, pypdf" 2>/dev/null; then
    echo "[info] Creating virtualenv at $VENV ..."
    rm -rf "$VENV"
    python3 -m venv "$VENV"
    "$VENV/bin/python3" -m pip install --upgrade pip
    "$VENV/bin/python3" -m pip install -r "$DIR/requirements.txt"
fi

exec "$VENV/bin/python3" "$DIR/release_wizard.py" "$@"
