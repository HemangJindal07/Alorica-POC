#!/bin/bash
# Double-click (macOS): start the dashboard on 127.0.0.1 and open the Files page in the browser.
# If the dashboard is already running on the port, it is reused (no second server).
cd "$(dirname "$0")/.." || exit 1
PORT="${PORT:-8501}"
BASE="http://127.0.0.1:${PORT}"
URL="${BASE}/"
healthy() { curl -fsS --max-time 2 "${BASE}/_stcore/health" >/dev/null 2>&1; }

if healthy; then
  echo "Dashboard already running at ${BASE}; opening it."
  open "${URL}"
  exit 0
fi
PY=".venv/bin/python"
[ -x "${PY}" ] || PY="python3"
echo "Starting the dashboard at ${BASE} (close this window or press Ctrl-C to stop it)."
"${PY}" -m streamlit run src/dashboard/app.py --server.address 127.0.0.1 --server.port "${PORT}" \
  --server.headless true --browser.gatherUsageStats false &
SERVER=$!
for _ in $(seq 1 60); do
  if healthy; then open "${URL}"; break; fi
  if ! kill -0 "${SERVER}" 2>/dev/null; then echo "The dashboard did not start."; exit 1; fi
  sleep 1
done
wait "${SERVER}"
