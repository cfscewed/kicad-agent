#!/usr/bin/env bash
# The part that runs on cnat; started by install.sh from LLM-Machine.
set -euo pipefail
IN="$(cd "$(dirname "$0")" && pwd)"; D="$HOME/brief-builder"; UNIT=/etc/systemd/system/brief-builder.service
[ "$(id -u)" -ne 0 ] || { echo "Do not run this as root."; exit 1; }
sudo -v
PY=/opt/clusterhub/venv/bin/python
if ! "$PY" -c 'import sys, mcp, httpx; assert sys.version_info >= (3, 9)' 2>/dev/null; then
  PY="$D/venv/bin/python"
  if ! "$PY" -c 'import mcp, httpx' 2>/dev/null; then
    echo "    making a Python environment"; mkdir -p "$D"
    python3 -m venv "$D/venv" && "$D/venv/bin/pip" -q install mcp httpx || { echo "Could not install the Python packages."; exit 1; }
  fi
fi
used() { "$PY" - "$1" <<'P'
import socket, sys
s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try: s.bind(("0.0.0.0", int(sys.argv[1])))
except OSError: sys.exit(0)
sys.exit(1)
P
}
PORT="$(sed -n 's/^BB_PORT=//p' "$D/settings.env" 2>/dev/null || true)"
sudo systemctl stop brief-builder.service 2>/dev/null || true
if [ -z "$PORT" ] || used "$PORT"; then
  PORT=""; for p in $(seq 8790 8799); do used "$p" || { PORT="$p"; break; }; done
  [ -n "$PORT" ] || { echo "Ports 8790 to 8799 are all in use."; exit 1; }
fi
mkdir -p "$D/data" "$D/home/.config/kicad-agent"; chmod 700 "$D" "$D/home"
rm -rf "$D/app.old"; [ -d "$D/app" ] && mv "$D/app" "$D/app.old"
cp "$D/settings.env" "$D/settings.old" 2>/dev/null || true
cp -r "$IN/app" "$D/app"; cp "$IN/remove.sh" "$D/remove.sh"
umask 077
cp "$IN/parts.env" "$D/home/.config/kicad-agent/parts.env"
{ cat "$IN/llm.env"; echo "BB_PORT=$PORT"; echo "BB_DATA=$D/data"; echo "BB_HOME=$D/home"
  echo "BB_PARTS_URL=$(sed -n 's/^ *PARTS_URL *= *//p' "$IN/parts.env" | tail -1)"; } > "$D/settings.env"
umask 022
sudo tee "$UNIT" >/dev/null <<U
[Unit]
Description=Board brief builder (makes .md files for the KiCad agent)
After=network-online.target
Wants=network-online.target

[Service]
User=$(id -un)
WorkingDirectory=$D/app
EnvironmentFile=$D/settings.env
Environment=PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ExecStart=$PY $D/app/server.py
Restart=on-failure
RestartSec=5
Nice=5

[Install]
WantedBy=multi-user.target
U
sudo systemctl daemon-reload; sudo systemctl enable brief-builder.service >/dev/null 2>&1 || true
sudo systemctl start brief-builder.service || true
ok=""; for _ in $(seq 20); do sleep 1; "$PY" "$D/app/selftest.py" up "$PORT" 2>/dev/null && { ok=1; break; }; done
if [ -z "$ok" ]; then
  echo "THE PROGRAM DID NOT START:"; sudo journalctl -u brief-builder -n 15 --no-pager || true
  if [ -d "$D/app.old" ]; then
    sudo systemctl stop brief-builder.service || true
    rm -rf "$D/app"; mv "$D/app.old" "$D/app"; mv "$D/settings.old" "$D/settings.env" 2>/dev/null || true
    sudo systemctl start brief-builder.service || true; echo "The version from before is running again."
  else bash "$D/remove.sh" --keep-data; fi
  exit 1
fi
rm -f "$D/settings.old"
echo "    running; now checking an example of 334 parts with your libraries (about 2 minutes the first time)"
"$PY" "$D/app/selftest.py" check "$PORT" || echo "The page works, but the example check did not pass. Send Claude the lines above."
echo; echo "Installed. Open  http://${CNAT_IP:-$(hostname -I | awk '{print $1}')}:$PORT"
echo "Remove it again (on cnat):  bash ~/brief-builder/remove.sh"
if sudo ufw status 2>/dev/null | grep -q '^Status: active' && ! sudo ufw status | grep -q "^$PORT"; then
  echo "The firewall on cnat is on. If the page does not open, run on cnat:  sudo ufw allow from <your LAN, like 10.0.0.0/24> to any port $PORT proto tcp"
fi
