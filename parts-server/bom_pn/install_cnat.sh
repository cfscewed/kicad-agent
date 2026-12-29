#!/usr/bin/env bash
# bom_pn v1 - adds the bom_parts tool (MFG PN + manufacturer per BOM line, from DigiKey) to cnat's parts server.
# Run ON cnat:  bash ~/bom_pn_v1/install_cnat.sh
# 1. backup  2. mock self-test with the server's Python  3. register the tool (guarded) + restart  4. check it is listed
# Uses the DigiKey keys the server already has in /etc/clusterhub.env (same as find_parts). Undo: bash ~/rollback_bom_pn_v1.sh
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="${PM_ROOT:-/opt/clusterhub}"; APP="${PM_APP_DIR:-$ROOT/app}"; SUDO="${PM_SUDO-sudo}"; PORT="${PM_PORT:-8765}"
STAMP="$(date +%Y%m%d-%H%M%S)"; BK="$ROOT/backups/bom_pn-$STAMP"
[ -f "$APP/agent_server.py" ] && [ -f "$APP/part_maker/select.py" ] || { echo "ERROR: $APP/agent_server.py or part_maker/select.py not found - run this on cnat"; exit 1; }
UNIT="$(systemctl list-units --type=service --all --no-legend 2>/dev/null | awk '{print $1}' \
        | grep -iE 'clusterhub-agent-tools|agent-tools|agent_server' | head -1 || true)"
PY="${PM_PY:-}"
if [ -z "$PY" ] && [ -n "$UNIT" ]; then
  EXE="$(systemctl show -p ExecStart "$UNIT" 2>/dev/null | sed -n 's/.*path=\([^ ;]*\).*/\1/p' | head -1)"
  [ -n "$EXE" ] && [ -x "$(dirname "$EXE")/python" ] && PY="$(dirname "$EXE")/python"
fi
[ -z "$PY" ] && [ -x "$ROOT/venv/bin/python" ] && PY="$ROOT/venv/bin/python"
PY="${PY:-python3}"
echo "== bom_pn $(cat "$HERE/VERSION")   server unit: ${UNIT:-not found}   python: $PY"

# 1. backup + rollback script (first install only keeps the original)
if [ ! -f "$HOME/rollback_bom_pn_v1.sh" ]; then
  $SUDO mkdir -p "$BK"
  $SUDO cp -a "$APP/agent_server.py" "$BK/agent_server.py"
  cat > "$HOME/rollback_bom_pn_v1.sh" <<RB
#!/usr/bin/env bash
# Undo bom_pn v1 ($STAMP): agent_server.py back from $BK, bom_pn.py removed, server restarted.
set -e
$SUDO cp -a "$BK/agent_server.py" "$APP/agent_server.py"
$SUDO rm -f "$APP/part_maker/bom_pn.py"
${UNIT:+$SUDO systemctl restart "$UNIT"}
rm -f "\$0"; echo "bom_pn v1 removed (agent_server.py from $BK)"
RB
  chmod +x "$HOME/rollback_bom_pn_v1.sh"
  echo "   backup: $BK"
else
  echo "   bom_pn was installed before: keeping the first backup"
fi

# picks from an older version may be cached: start the cache fresh
$SUDO rm -f "$ROOT/data/bom_pn_cache.json"

# 2. module + mock self-test (nothing live touched yet if it fails)
PREV=""; if [ -f "$APP/part_maker/bom_pn.py" ]; then PREV="$(mktemp)"; $SUDO cat "$APP/part_maker/bom_pn.py" > "$PREV"; fi   # the version in use now
$SUDO cp "$HERE/part_maker/bom_pn.py" "$APP/part_maker/bom_pn.py"
$SUDO chown --reference="$APP/part_maker/select.py" "$APP/part_maker/bom_pn.py" 2>/dev/null || true
if ! PM_APP_DIR="$APP" "$PY" -I "$HERE/tests/run_tests_bom_pn.py" > /tmp/bom_pn_test.log 2>&1; then
  cat /tmp/bom_pn_test.log; echo "SELF-TEST FAILED - restoring"
  if [ -n "$PREV" ]; then $SUDO tee "$APP/part_maker/bom_pn.py" < "$PREV" >/dev/null; echo "The version from before is back."; else bash "$HOME/rollback_bom_pn_v1.sh"; fi
  exit 1
fi
echo "   self-test: $(grep RESULT /tmp/bom_pn_test.log)"

# 3. register + restart
$SUDO python3 "$HERE/tools/patch_server.py" "$APP/agent_server.py"
$SUDO "$PY" -m py_compile "$APP/agent_server.py"
if [ -z "$UNIT" ]; then echo "WARNING: parts server unit not found - restart it yourself"; exit 0; fi
$SUDO systemctl restart "$UNIT"
up=0
for i in $(seq 1 30); do curl -sf "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 && { up=1; break; }; sleep 2; done
if [ "$up" != 1 ]; then
  echo "ERROR: parts server did not come back - restoring"; bash "$HOME/rollback_bom_pn_v1.sh"
  $SUDO journalctl -u "$UNIT" -n 30 --no-pager || true; exit 1
fi

# 4. listed?
reg="$(python3 - "$PORT" <<'PY'
import json, sys, urllib.request
tok = ""
for l in open("/etc/clusterhub.env"):
    if l.strip().startswith("AGENT_TOOLS_TOKEN="):
        tok = l.split("=", 1)[1].strip().strip("\"'")
req = urllib.request.Request(f"http://127.0.0.1:{sys.argv[1]}/openapi.json", headers={"Authorization": f"Bearer {tok}"})
paths = json.load(urllib.request.urlopen(req, timeout=10)).get("paths", {})
print("yes" if "/bom_parts" in paths else "MISSING")
PY
)" || reg="?"
echo "   bom_parts registered: $reg"
if [ "$reg" = "MISSING" ]; then
  $SUDO journalctl -u "$UNIT" -n 200 --no-pager | grep -A3 "bom_pn tool not loaded" | tail -5 || true
  echo "bom_parts did not load - see above. Undo: bash ~/rollback_bom_pn_v1.sh"; exit 1
fi
echo "Installed bom_pn $(cat "$HERE/VERSION"). Live DigiKey check: sudo $PY $HERE/tools/bom_pn_live.py"
echo "Undo: bash ~/rollback_bom_pn_v1.sh"
