#!/bin/bash
# usaid-archives — USAID's archive editions, rebuilt: Flask + waitress on 127.0.0.1:$PORT, launchd KeepAlive.
# Data on the 8 TB drive: copy.db (what was copied), raw/ (the captures), search.db (search).
cd /opt/services/usaid-archives/app || exit 1
export PATH="/opt/homebrew/bin:/usr/bin:/bin"
export UA_DATA="/Volumes/8tb-ext/data/usaid-archives"
exec /opt/services/usaid-archives/venv/bin/waitress-serve --host=127.0.0.1 --port="${PORT:-8399}" --threads=12 app:app
