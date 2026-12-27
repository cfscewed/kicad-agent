#!/usr/bin/env bash
# Installs or updates the KiCad agent on LLM-Machine. Usage: bash install.sh [agent dir]   (default ~/kicad-agent)
# Keeps your settings (~/.config/kicad-agent), my_layout_rules.md and runs/. The old code goes to backups/.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; AG="${1:-$HOME/kicad-agent}"; K="$AG/kicad_agent"; CFG="$HOME/.config/kicad-agent"
if pgrep -f 'python[^ ]* (run|rebuild_pcb)\.py ' >/dev/null; then echo "A design is running. Wait for it to finish. Nothing changed."; exit 1; fi
mkdir -p "$AG"; PY="$AG/.venv/bin/python3"
[ -x "$PY" ] || python3 -m venv "$AG/.venv"
"$PY" -c 'import httpx, mcp, openpyxl' 2>/dev/null || "$PY" -m pip install -q -r "$HERE/requirements.txt"
# the machines' addresses are settings: take them over from code that still has them written in
if [ ! -f "$CFG/machines.env" ] && [ -f "$K/pcb.py" ]; then
  PI="$(sed -n 's/^PI = os.environ.get("KICAD_PI", "\([^"]*\)").*/\1/p' "$K/pcb.py")"
  NAS="$(sed -n 's/^NAS_SHARE = "\([^"]*\)".*/\1/p' "$K/core.py")"
  if [ -n "$PI" ] && [ -n "$NAS" ]; then
    mkdir -p "$CFG"; chmod 700 "$CFG"
    LLM="$(hostname -I 2>/dev/null | awk '{print $1}')"
    printf 'KICAD_PI=%s\nNAS_SHARE=%s\nLLM_HOST=%s\n' "$PI" "$NAS" "$LLM" > "$CFG/machines.env"
    echo "Wrote $CFG/machines.env with the addresses from the installed agent."
  else echo "Make $CFG/machines.env first (see config/machines.env.example). Nothing changed."; exit 1; fi
fi
# import the new code before touching the installed one
(cd "$HERE" && PYTHONDONTWRITEBYTECODE=1 "$PY" -c 'from kicad_agent import planner, brief_plan, board_rules, pcb, layout_step, part_step') \
  || { echo "The new code does not import. Nothing changed."; exit 1; }
if [ -d "$K" ]; then
  BK="$AG/backups/repo-install-$(date +%Y%m%d-%H%M%S)"; mkdir -p "$BK"
  cp -a "$K" "$BK/"; for f in run.py rebuild_pcb.py; do if [ -f "$AG/$f" ]; then cp -p "$AG/$f" "$BK/"; fi; done
  echo "Backup of the old code: $BK"
fi
mkdir -p "$K" "$AG/tools"
cp "$HERE"/kicad_agent/*.py "$HERE"/kicad_agent/*.json "$HERE"/kicad_agent/*.md "$K/"
cp "$HERE/run.py" "$HERE/rebuild_pcb.py" "$HERE/sample_spec.json" "$AG/"; cp "$HERE"/tools/*.py "$AG/tools/"
[ -f "$AG/my_layout_rules.md" ] || cp "$HERE/my_layout_rules.md" "$AG/"
mkdir -p "$CFG"; chmod 700 "$CFG"
for f in machines.env parts.env forgejo.env nas.cred; do [ -f "$CFG/$f" ] || echo "Still needed: $CFG/$f (see config/$f.example)"; done
echo "Installed the KiCad agent in $AG."
