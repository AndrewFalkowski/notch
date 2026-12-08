#!/usr/bin/env bash
# Try the reader prototype on a fresh toy notebook. Touches no real notebook,
# never syncs, and does not change the installed `notch`.
set -euo pipefail
if [ ! -t 0 ] || [ ! -t 1 ]; then
    echo "try-reader: needs a real terminal; open one and run $0 there" >&2
    exit 1
fi
here="$(cd "$(dirname "$0")/.." && pwd)"
notebook="${NOTCH_DEMO_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/notch-reader-demo}"
uv sync --quiet --project "$here"
"$here/.venv/bin/python" "$here/demo/make_toy_notebook.py" "$notebook" >/dev/null
export NB_DIR="$notebook" NOTCH_NO_SYNC=1
# Run under the name "notch", so terminals that show the running command (Ptyxis)
# show "notch" rather than a long uv command. Python finds its environment from
# that name through PATH, so the project's .venv/bin must come first.
export PATH="$here/.venv/bin:$PATH"
exec -a notch "$here/.venv/bin/python" -m notch.reader
