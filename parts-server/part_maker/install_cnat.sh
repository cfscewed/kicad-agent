#!/usr/bin/env bash
# part_maker installer - run ON cnat:  bash ~/part_maker_v1.9.1/install_cnat.sh
# 1. backups  2. finds the parts server's own Python (its venv) and installs pdfplumber there
# 3. installs the package next to partlib.py  4. mock self-tests with that Python
# 5. registers make_part / make_part_status (guarded import) and restarts the server; rolls back if it won't start
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="${PM_ROOT:-/opt/clusterhub}"
APP="${PM_APP_DIR:-$ROOT/app}"
SUDO="${PM_SUDO-sudo}"
STAMP="$(date +%Y%m%d-%H%M%S)"
BK="$ROOT/backups/part_maker-$STAMP"
PORT="${PM_PORT:-8765}"

[ -f "$APP/partlib.py" ] || { echo "ERROR: $APP/partlib.py not found - run this on cnat"; exit 1; }
echo "== part_maker $(cat "$HERE/VERSION") -> $APP/part_maker"

# the parts server's unit and Python
UNIT="$(systemctl list-units --type=service --all --no-legend 2>/dev/null | awk '{print $1}' \
        | grep -iE 'clusterhub-agent-tools|agent-tools|agent_server' | head -1 || true)"
PY="${PM_PY:-}"
if [ -z "$PY" ] && [ -n "$UNIT" ]; then
  EXE="$(systemctl show -p ExecStart "$UNIT" 2>/dev/null | sed -n 's/.*path=\([^ ;]*\).*/\1/p' | head -1)"
  [ -n "$EXE" ] && [ -x "$(dirname "$EXE")/python" ] && PY="$(dirname "$EXE")/python"
fi
[ -z "$PY" ] && [ -x "$ROOT/venv/bin/python" ] && PY="$ROOT/venv/bin/python"
PY="${PY:-python3}"
echo "   server unit: ${UNIT:-not found}   python: $PY"

# 1. backups
$SUDO mkdir -p "$BK"
if [ -e "$APP/part_maker" ]; then $SUDO cp -a "$APP/part_maker" "$BK/app_part_maker"; fi
if [ -e "$ROOT/part_maker_v1" ]; then $SUDO cp -a "$ROOT/part_maker_v1" "$BK/part_maker_v1"; fi
if [ -f "$APP/agent_server.py" ]; then $SUDO cp -a "$APP/agent_server.py" "$BK/agent_server.py"; fi
echo "   backup: $BK"

# 2. pdfplumber in the server's Python (and system python3 for the command-line tools)
for P in "$PY" python3; do
  if ! "$P" -c "import pdfplumber" 2>/dev/null; then
    echo "== installing pdfplumber for $P"
    if [ "$P" = python3 ]; then
      $SUDO apt-get install -y python3-pdfplumber >/dev/null 2>&1 || $SUDO python3 -m pip install --break-system-packages pdfplumber
    else
      $SUDO "$P" -m pip install pdfplumber
    fi
  fi
  echo "   $P: pdfplumber $("$P" -c 'import pdfplumber; print(pdfplumber.__version__)')"
done

# 3. package (atomic swap) + bundle copy in $ROOT/part_maker_v1 (tests, tools)
$SUDO rm -rf "$APP/part_maker.new"
$SUDO cp -a "$HERE/part_maker" "$APP/part_maker.new"
$SUDO find "$APP/part_maker.new" -name __pycache__ -prune -exec rm -rf {} +
$SUDO rm -rf "$APP/part_maker"
$SUDO mv "$APP/part_maker.new" "$APP/part_maker"
$SUDO chown -R --reference="$APP/partlib.py" "$APP/part_maker" 2>/dev/null || true
if [ "$HERE" != "$ROOT/part_maker_v1" ]; then
  $SUDO rm -rf "$ROOT/part_maker_v1"
  $SUDO cp -a "$HERE" "$ROOT/part_maker_v1"
fi

# 4. mock self-tests with the server's Python (nothing live touched yet)
echo "== self-tests (mocks)"
cd "$ROOT/part_maker_v1"
for t in tests/run_tests.py tests/run_tests_v19.py; do
  log="/tmp/part_maker_$(basename "$t" .py).log"
  if "$PY" -I "$t" > "$log" 2>&1; then
    echo "   $t: $(grep RESULT "$log")"
  else
    cat "$log"; echo "SELF-TEST FAILED - parts server not touched. Backup: $BK"; exit 1
  fi
done

# 5. register the tools and restart the parts server
if [ "${PM_SKIP_SERVER:-0}" = "1" ]; then echo "PM_SKIP_SERVER=1: server not patched"; exit 0; fi
$SUDO python3 "$HERE/tools/patch_cnat.py" "$APP/agent_server.py"
$SUDO "$PY" -m py_compile "$APP/agent_server.py"
if [ -z "$UNIT" ]; then
  echo "WARNING: parts server unit not found - restart it yourself, then: curl -s http://127.0.0.1:$PORT/health"; exit 0
fi
echo "== restarting $UNIT"
$SUDO systemctl restart "$UNIT"
up=0
for i in $(seq 1 30); do
  if curl -sf "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then up=1; break; fi; sleep 2
done
if [ "$up" != 1 ]; then
  echo "ERROR: parts server did not come back - restoring agent_server.py from $BK"
  $SUDO cp -a "$BK/agent_server.py" "$APP/agent_server.py"
  $SUDO systemctl restart "$UNIT"
  $SUDO journalctl -u "$UNIT" -n 30 --no-pager || true
  exit 1
fi
reg="$(python3 - "$PORT" <<'PY'
import json, sys, urllib.request
tok = ""
for l in open("/etc/clusterhub.env"):
    if l.strip().startswith("AGENT_TOOLS_TOKEN="):
        tok = l.split("=", 1)[1].strip().strip("\"'")
req = urllib.request.Request(f"http://127.0.0.1:{sys.argv[1]}/openapi.json", headers={"Authorization": f"Bearer {tok}"})
paths = json.load(urllib.request.urlopen(req, timeout=10)).get("paths", {})
print(", ".join(p.strip("/") for p in paths if "make_part" in p or "find_parts" in p or "review_part" in p) or "MISSING")
PY
)"
echo "   tools registered: $reg"
case "$reg" in *find_parts*) ;; MISSING) ;; *) echo "   NOTE: find_parts not registered - see: sudo journalctl -u $UNIT -n 100 | grep part_maker";; esac
if [ "$reg" = "MISSING" ]; then
  echo "The server is up but part_maker did not load:"
  $SUDO journalctl -u "$UNIT" -n 200 --no-pager | grep -A3 "part_maker tools not loaded" | tail -5 || true
  exit 1
fi

# 6. review page service (port 8770), same user and Python as the parts server
RUSER="$(systemctl show -p User "$UNIT" 2>/dev/null | cut -d= -f2)"
RPORT="${PM_REVIEW_PORT:-8770}"
echo "== review page: part-maker-review.service on port $RPORT (user ${RUSER:-root})"
$SUDO tee /etc/systemd/system/part-maker-review.service >/dev/null <<UNITEOF
[Unit]
Description=part_maker review page (port $RPORT)
After=network-online.target $UNIT

[Service]
WorkingDirectory=$APP
EnvironmentFile=/etc/clusterhub.env
ExecStart=$PY -m uvicorn part_maker.review_app:app --host 0.0.0.0 --port $RPORT
Restart=on-failure
${RUSER:+User=$RUSER}

[Install]
WantedBy=multi-user.target
UNITEOF
$SUDO systemctl daemon-reload
$SUDO systemctl enable part-maker-review.service >/dev/null 2>&1
$SUDO systemctl restart part-maker-review.service
rup=0
for i in $(seq 1 20); do
  if curl -sf "http://127.0.0.1:$RPORT/health" >/dev/null 2>&1; then rup=1; break; fi; sleep 2
done
if [ "$rup" = 1 ]; then
  echo "   review page up: http://$(hostname -I | awk '{print $1}'):$RPORT/"
else
  echo "WARNING: review page did not start (parts server is fine):"
  $SUDO journalctl -u part-maker-review.service -n 20 --no-pager || true
fi
echo
echo "Installed. Live DigiKey check on cnat (searches only):"
echo "  cd $ROOT/app && sudo $PY $(cd "$(dirname "$0")" && pwd)/tools/pm_find_check.py"
