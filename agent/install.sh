#!/usr/bin/env bash
# Installs or updates the KiCad agent on LLM-Machine. Usage: bash install.sh [agent dir]   (default ~/kicad-agent)
# Keeps your settings (~/.config/kicad-agent), my_layout_rules.md and runs/. The old code goes to backups/.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; AG="${1:-$HOME/kicad-agent}"; K="$AG/kicad_agent"; CFG="$HOME/.config/kicad-agent"
if pgrep -f 'python[^ ]* (-u )?(run|rebuild_pcb|redraw_schematic|add_teardrops|review_design|complete_bom)\.py ' >/dev/null; then echo "A design is running. Wait for it to finish. Nothing changed."; exit 1; fi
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
(cd "$HERE" && PYTHONDONTWRITEBYTECODE=1 "$PY" -c 'from kicad_agent import planner, brief_plan, board_rules, pcb, layout_step, part_step, whole_check, power_tree, design_review, simulate, bom_gate, fab_rules, kicad_host, pairs, bga, extra_rules') \
  || { echo "The new code does not import. Nothing changed."; exit 1; }
if [ -d "$K" ]; then
  BK="$AG/backups/repo-install-$(date +%Y%m%d-%H%M%S)"; mkdir -p "$BK"
  cp -a "$K" "$BK/"; for f in run.py rebuild_pcb.py redraw_schematic.py add_teardrops.py review_design.py complete_bom.py; do if [ -f "$AG/$f" ]; then cp -p "$AG/$f" "$BK/"; fi; done
  RB="$AG/rollback_repo_install.sh"                 # undoes the newest install
  {
    echo '#!/usr/bin/env bash'
    echo '# Puts the agent code from before the last repo install back. Settings, my_layout_rules.md and runs/ stay as they are.'
    echo 'set -e'
    echo "[ -f \"$BK/kicad_agent/planner.py\" ] || { echo \"The backup $BK is gone. Nothing changed.\"; exit 1; }"
    echo "mv \"$K\" \"$BK/replaced_kicad_agent\"; cp -a \"$BK/kicad_agent\" \"$K\""
    for f in run.py rebuild_pcb.py redraw_schematic.py add_teardrops.py review_design.py complete_bom.py; do if [ -f "$BK/$f" ]; then echo "cp -p \"$BK/$f\" \"$AG/$f\""; fi; done
    echo "rm -f \"$RB\"; echo \"Agent code restored from $BK\""
  } > "$RB"
  chmod +x "$RB"
  echo "Backup of the old code: $BK"
fi
mkdir -p "$K" "$AG/tools"
for f in "$K"/*.py; do [ ! -f "$f" ] || [ -f "$HERE/kicad_agent/$(basename "$f")" ] || rm -f "$f"; done   # modules that were renamed or dropped (they are in the backup)
cp "$HERE"/kicad_agent/*.py "$HERE"/kicad_agent/*.json "$HERE"/kicad_agent/*.md "$K/"
cp "$HERE/run.py" "$HERE/rebuild_pcb.py" "$HERE/redraw_schematic.py" "$HERE/add_teardrops.py" "$HERE/review_design.py" "$HERE/complete_bom.py" "$HERE/setup_kicad_host.sh" "$HERE/sample_spec.json" "$AG/"; cp "$HERE"/tools/*.py "$AG/tools/"
[ -f "$AG/my_layout_rules.md" ] || cp "$HERE/my_layout_rules.md" "$AG/"
mkdir -p "$CFG"; chmod 700 "$CFG"
for f in machines.env parts.env forgejo.env nas.cred; do [ -f "$CFG/$f" ] || echo "Still needed: $CFG/$f (see config/$f.example)"; done
command -v ngspice >/dev/null || echo "Recommended: sudo apt install ngspice (without it the power-up simulation is skipped)"
echo "Installed the KiCad agent in $AG."
echo "To build boards on this machine and not on the Pi, once: bash $AG/setup_kicad_host.sh"
if [ -f "$AG/rollback_repo_install.sh" ]; then echo "Undo: bash $AG/rollback_repo_install.sh"; fi
