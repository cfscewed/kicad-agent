#!/usr/bin/env bash
# altium_agent_v1.3: turns KiCad projects from Forgejo into Altium projects, from the dashboard chat or the command line.
# Installs ~/altium-agent with its own Python packages (about 400 MB) and adds one block to the dashboard. The KiCad agent isn't touched.
# Usage: bash install.sh [--no-dashboard] [--force]      Safe to run again.
# Undo:  bash ~/altium-agent/rollback_altium_v1.sh
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
AG="${ALTIUM_AGENT_HOME:-$HOME/altium-agent}"; D="${DASH_DIR:-$HOME/llm-dashboard}"; CFG="$HOME/.config/kicad-agent"
DASH=1; FORCE=0
for a in "$@"; do case "$a" in --no-dashboard) DASH=0 ;; --force) FORCE=1 ;; *) echo "Unknown option $a"; exit 1 ;; esac; done

echo "==> Checks"
for f in altium_agent/cli.py altium_agent/package.py altium_agent/pcb_out.py altium_agent/sch_out.py run_altium.py requirements.txt dashboard/altium_chat.py dashboard/patch_altium.py; do
  [ -f "$HERE/$f" ] || { echo "Missing $f in $HERE (unzip the whole folder). Nothing was changed."; exit 1; }
done
python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' || { echo "It needs Python 3.12 or newer, this machine has $(python3 -V). Nothing was changed."; exit 1; }
command -v git >/dev/null || { echo "git is missing: sudo apt install git. Nothing was changed."; exit 1; }
[ -f "$CFG/forgejo.env" ] || echo "    Note: $CFG/forgejo.env is missing, so it can only use projects on this computer."
if [ ! -f "$D/app.py" ] && [ $DASH = 1 ]; then echo "    No dashboard at $D, installing the command only."; DASH=0; fi
if [ $DASH = 1 ] && [ $FORCE = 0 ] && pgrep -f -- "-u run\.py" >/dev/null; then
  echo "A KiCad design is running, and restarting the dashboard would stop it. Nothing was changed."
  echo "Run this again when it's finished, or add --force."; exit 1
fi
[ "$(df -Pk "$HOME" | awk 'NR==2{print int($4/1048576)}')" -ge 2 ] || { echo "Less than 2 GB free. Nothing was changed."; exit 1; }
if [ $DASH = 1 ]; then sudo -v; fi
echo "    ok"

echo "==> Converter in $AG (the first time this downloads about 150 MB)"
mkdir -p "$AG/backups"
if [ -d "$AG/altium_agent" ]; then B="$AG/backups/$(date +%Y%m%d-%H%M%S)-$$"; mkdir -p "$B"; cp -rp "$AG/altium_agent" "$AG/run_altium.py" "$B/"; fi
[ -x "$AG/.venv/bin/python" ] || python3 -m venv "$AG/.venv" || { echo "Python's venv is missing: sudo apt install python3-venv, then run this again."; exit 1; }
"$AG/.venv/bin/pip" install -q --disable-pip-version-check -r "$HERE/requirements.txt"
rm -rf "$AG/altium_agent"; cp -r "$HERE/altium_agent" "$AG/"; cp "$HERE/run_altium.py" "$AG/"
printf '#!/usr/bin/env bash\nexport ALTIUM_AGENT_HOME="%s"\nexec "%s/.venv/bin/python" "%s/run_altium.py" "$@"\n' "$AG" "$AG" "$AG" > "$AG/altium-agent"; chmod +x "$AG/altium-agent"
if ! "$AG/altium-agent" --help >/dev/null; then echo "The converter doesn't start. The dashboard was not changed."; exit 1; fi

echo "==> Test"
if [ -f "$CFG/forgejo.env" ]; then
  if N="$("$AG/altium-agent" --list 2>/dev/null)"; then echo "    Forgejo: $(printf '%s\n' "$N" | grep -c .) projects, newest: $(printf '%s\n' "$N" | head -n 3 | paste -sd' ')"
  else echo "    Forgejo can't be reached right now (see $CFG/forgejo.env). The rest is installed anyway."; fi
fi
P="$(ls -rS "${KICAD_WORK:-$HOME/kicad-work}"/*/*.kicad_pcb 2>/dev/null | head -n 1 || true)"
if [ -n "$P" ]; then
  T="$(mktemp -d)"; echo "    converting a copy of $(basename "$(dirname "$P")") (nothing is uploaded, up to a minute)"
  if "$AG/altium-agent" --folder "$(dirname "$P")" --out "$T" --no-save >"$T/log" 2>&1; then echo "    $(grep -m1 'pins are the same' "$T/log" | sed 's/^\[altium\] //')"
  else echo "    That project could not be converted:"; tail -n 8 "$T/log" | cut -c1-300; echo "    The installation goes on; other projects may work."; fi
  rm -rf "$T"
fi

cat > "$AG/rollback_altium_v1.sh" <<EOR
#!/usr/bin/env bash
# Takes the Altium block out of the dashboard. Other add-ons stay. The Altium projects on Forgejo and the NAS stay too.
set -e
if grep -q "altium v1 >>>" "$D/app.py" 2>/dev/null; then
  python3 "$AG/patch_altium.py" "$D" --remove
  rm -f "$D/altium_chat.py"
  sudo systemctl restart llm-dashboard; sleep 4
  echo "dashboard: \$(systemctl is-active llm-dashboard)"
fi
echo "To delete the converter as well: rm -r $AG"
EOR
cp "$HERE/dashboard/patch_altium.py" "$AG/"

if [ $DASH = 1 ]; then
  echo "==> Dashboard"
  BK="$D/backups/altium_v1-$(date +%Y%m%d-%H%M%S)-$$"; mkdir -p "$BK"; cp -p "$D/app.py" "$BK/"
  if [ -f "$D/altium_chat.py" ]; then cp -p "$D/altium_chat.py" "$BK/"; fi
  undo() {
    cp -p "$BK/app.py" "$D/app.py"
    if [ -f "$BK/altium_chat.py" ]; then cp -p "$BK/altium_chat.py" "$D/"; else rm -f "$D/altium_chat.py"; fi
    sudo systemctl restart llm-dashboard; echo "Put the dashboard back as it was. The command $AG/altium-agent works."; exit 1
  }
  cp "$HERE/dashboard/altium_chat.py" "$D/"
  python3 "$HERE/dashboard/patch_altium.py" "$D" || undo
  sudo systemctl restart llm-dashboard
  for i in $(seq 1 25); do curl -s -o /dev/null http://127.0.0.1:8080/ && break; sleep 1; done
  if [ "$(systemctl is-active llm-dashboard)" != active ] || ! curl -s http://127.0.0.1:8080/api/altium/file/run-test/test-Altium.zip | grep -q "Altium project"; then
    echo "The dashboard didn't start with the Altium part. Last log lines:"; journalctl -u llm-dashboard -n 20 --no-pager | cut -c1-200 || true
    undo
  fi
  echo "    dashboard: active"
fi
echo
echo "Done. In the dashboard: attach the board's .md and write  make this an altium project"
echo "Or here:  $AG/altium-agent board.md      $AG/altium-agent --list"
echo "Undo: bash $AG/rollback_altium_v1.sh"
